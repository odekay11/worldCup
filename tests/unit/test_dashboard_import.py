from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock


def test_dashboard_app_imports() -> None:
    streamlit_mock = MagicMock()
    streamlit_mock.cache_data = lambda **_kwargs: (lambda fn: fn)
    sys.modules["streamlit"] = streamlit_mock

    app_path = Path(__file__).resolve().parents[2] / "dashboard" / "app.py"
    spec = importlib.util.spec_from_file_location("dashboard_app", app_path)
    assert spec is not None
    assert spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    assert hasattr(module, "render")
    assert hasattr(module, "compute_pnl_summary")
    assert hasattr(module, "trigger_kill_switch")
