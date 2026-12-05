import importlib


def test_commercial_exporters_are_callable():
    mod = importlib.import_module("app.commercial.document_export")
    assert callable(getattr(mod, "create_commercial_proposal_docx", None))
    assert callable(getattr(mod, "create_commercial_proposal_xlsx", None))
