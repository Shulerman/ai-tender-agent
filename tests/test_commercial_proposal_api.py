from fastapi.testclient import TestClient
import pytest

from app import main as main_module
from app.database import SessionLocal
from tests.test_commercial_proposal_service import scenario


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def client(db):
    def override_get_db():
        yield db

    main_module.app.dependency_overrides[main_module.get_db] = override_get_db
    try:
        with TestClient(main_module.app) as test_client:
            yield test_client
    finally:
        main_module.app.dependency_overrides.pop(main_module.get_db, None)


def test_create_proposal_api_returns_version_and_item_snapshots(client, db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)

    response = client.post(
        f"/commercial/analyses/{analysis.id}/proposals",
        json={
            "tender_analysis_id": tender_analysis.id,
            "match_selections": {str(requirement.id): match.id},
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["commercial_analysis_id"] == analysis.id
    assert result["tender_analysis_id"] == tender_analysis.id
    assert result["version"] == 1
    assert result["status"] == "Готово"
    assert result["total_amount"] == 250
    assert len(result["items"]) == 1
    assert result["items"][0]["tender_requirement_id"] == requirement.id
    assert result["items"][0]["product_id"] == product.id
    assert result["items"][0]["offer_id"] == offer.id
    assert result["items"][0]["product_name_snapshot"] == product.name


def test_create_proposal_api_keeps_unselected_requirement(client, db):
    analysis, tender_analysis, requirement, _, _, _ = scenario(db)

    response = client.post(
        f"/commercial/analyses/{analysis.id}/proposals",
        json={
            "tender_analysis_id": tender_analysis.id,
            "match_selections": {},
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "Неполное"
    assert result["total_amount"] is None
    assert len(result["items"]) == 1
    assert result["items"][0]["tender_requirement_id"] == requirement.id
    assert result["items"][0]["commercial_match_id"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"tender_analysis_id": True},
        {"tender_analysis_id": "1"},
        {"tender_analysis_id": 0},
        {"tender_analysis_id": 1, "unexpected": True},
        {"tender_analysis_id": 1, "match_selections": []},
        {"tender_analysis_id": 1, "match_selections": {"1": True}},
        {"tender_analysis_id": 1, "match_selections": {"0": 1}},
        {"tender_analysis_id": 1, "match_selections": {"1": "2"}},
    ],
)
def test_create_proposal_api_rejects_invalid_payload(client, db, payload):
    _, analysis, _, _ = __import__("tests.test_commercial_matcher_api", fromlist=["create_scenario"]).create_scenario(db)

    response = client.post(
        f"/commercial/analyses/{analysis.id}/proposals",
        json=payload,
    )
    assert response.status_code == 422


def test_create_proposal_api_returns_404_for_missing_analysis(client):
    response = client.post(
        "/commercial/analyses/999999/proposals",
        json={"tender_analysis_id": 1},
    )
    assert response.status_code == 404


def test_create_proposal_api_rejects_match_from_another_requirement(client, db):
    analysis, tender_analysis, requirement, _, _, _ = scenario(db)
    other_analysis, _, _, _, _, other_match = scenario(db)

    response = client.post(
        f"/commercial/analyses/{analysis.id}/proposals",
        json={
            "tender_analysis_id": tender_analysis.id,
            "match_selections": {str(requirement.id): other_match.id},
        },
    )

    assert response.status_code == 422