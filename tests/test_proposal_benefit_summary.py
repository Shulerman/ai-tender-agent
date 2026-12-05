from decimal import Decimal
import pytest

from app.commercial.service import build_proposal_benefit_summary


def test_build_proposal_benefit_summary_missing_proposal(monkeypatch):
    class DummyDB:
        def get(self, model, pk):
            return None

    with pytest.raises(ValueError):
        build_proposal_benefit_summary(DummyDB(), proposal_id=999)
