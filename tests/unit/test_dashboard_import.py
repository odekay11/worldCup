from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path
from unittest.mock import MagicMock


def _load_dashboard_module():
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
    return module


def test_dashboard_app_imports() -> None:
    module = _load_dashboard_module()
    assert hasattr(module, "render")
    assert hasattr(module, "compute_pnl_summary")
    assert hasattr(module, "trigger_kill_switch")


def test_capital_timeline_empty_fills_returns_empty_list() -> None:
    module = _load_dashboard_module()
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            qty INTEGER,
            price_cents INTEGER,
            filled_at TEXT
        )
        """
    )
    assert module.capital_timeline(conn) == []
    conn.close()


def test_capital_timeline_accumulates_deployed_capital_by_fill_time() -> None:
    module = _load_dashboard_module()
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            qty INTEGER,
            price_cents INTEGER,
            filled_at TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO fills (order_id, qty, price_cents, filled_at) VALUES (?, ?, ?, ?)",
        [
            (1, 10, 50, "2026-06-23T10:00:00+00:00"),
            (2, 5, 40, "2026-06-23T11:00:00+00:00"),
        ],
    )
    timeline = module.capital_timeline(conn)
    conn.close()

    assert len(timeline) == 2
    assert timeline[0]["deployed_usd"] == 5.0
    assert timeline[1]["deployed_usd"] == 7.0
