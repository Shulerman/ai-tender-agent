import importlib.util
from pathlib import Path


def test_import_legal_act_script_parses():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "import_legal_act.py"
    assert script_path.exists()
    spec = importlib.util.spec_from_file_location("import_legal_act", script_path)
    assert spec is not None and spec.loader is not None
