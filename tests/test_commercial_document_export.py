import importlib
from pathlib import Path

import pytest


def test_document_export_module_loads():
    mod = importlib.import_module("app.commercial.document_export")
    assert mod is not None
    assert hasattr(mod, "_display")
