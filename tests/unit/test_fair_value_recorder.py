from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from soccer_bot.persistence.db import init_db
from soccer_bot.strategies.probability.recorder import (
    FairValueRecorder,
    MatchResultPrediction,
)


FIXED_NOW = datetime(2026, 6, 23, 12, 0, 0, tzinfo=UTC)


def _sample_inputs() -> dict:
    return {
        "fixture_id": 12345,
        "home_team": "USA",
        "away_team": "ENG",
        "home_elo": 1520.5,
        "away_elo": 1610.2,
        "home_form": 0.62,
        "away_form": 0.71,
        "timestamp": FIXED_NOW.isoformat(),
    }


def _sample_prediction() -> MatchResultPrediction:
    return {
        "home": "KXMATCH-USA-ENG-H",
        "draw": "KXMATCH-USA-ENG-D",
        "away": "KXMATCH-USA-ENG-A",
        "probs": {"home": 0.31, "draw": 0.27, "away": 0.42},
        "inputs": _sample_inputs(),
    }


def _stub_model() -> MatchResultPrediction:
    return _sample_prediction()


@pytest.fixture
async def db_conn(tmp_path):
    conn = await init_db(tmp_path / "fair_values.db")
    yield conn
    await conn.close()


@pytest.fixture
def recorder(db_conn):
    return FairValueRecorder(db_conn, now_provider=lambda: FIXED_NOW)


@pytest.mark.asyncio
async def test_record_persists_single_fair_value(recorder, db_conn):
    await recorder.record(
        "KXMATCH-USA-ENG-H",
        0.31,
        _sample_inputs(),
    )

    cursor = await db_conn.execute(
        "SELECT ticker, p_fair, inputs_json, created_at FROM fair_values"
    )
    rows = await cursor.fetchall()

    assert len(rows) == 1
    ticker, p_fair, inputs_json, created_at = rows[0]
    assert ticker == "KXMATCH-USA-ENG-H"
    assert p_fair == pytest.approx(0.31)
    assert created_at == FIXED_NOW.isoformat()
    assert json.loads(inputs_json) == _sample_inputs()


@pytest.mark.asyncio
async def test_record_serializes_full_input_snapshot(recorder, db_conn):
    inputs = _sample_inputs()
    await recorder.record("KXMATCH-USA-ENG-D", 0.27, inputs)

    cursor = await db_conn.execute("SELECT inputs_json FROM fair_values")
    row = await cursor.fetchone()
    snapshot = json.loads(row[0])

    assert snapshot["fixture_id"] == 12345
    assert snapshot["home_team"] == "USA"
    assert snapshot["away_team"] == "ENG"
    assert snapshot["home_elo"] == pytest.approx(1520.5)
    assert snapshot["away_elo"] == pytest.approx(1610.2)
    assert snapshot["home_form"] == pytest.approx(0.62)
    assert snapshot["away_form"] == pytest.approx(0.71)
    assert snapshot["timestamp"] == FIXED_NOW.isoformat()


@pytest.mark.asyncio
async def test_record_batch_persists_all_three_outcomes(recorder, db_conn):
    await recorder.record_batch(_sample_prediction())

    cursor = await db_conn.execute(
        "SELECT ticker, p_fair FROM fair_values ORDER BY ticker"
    )
    rows = await cursor.fetchall()

    assert rows == [
        ("KXMATCH-USA-ENG-A", pytest.approx(0.42)),
        ("KXMATCH-USA-ENG-D", pytest.approx(0.27)),
        ("KXMATCH-USA-ENG-H", pytest.approx(0.31)),
    ]


@pytest.mark.asyncio
async def test_record_batch_shares_inputs_snapshot(recorder, db_conn):
    prediction = _sample_prediction()
    await recorder.record_batch(prediction)

    cursor = await db_conn.execute("SELECT inputs_json FROM fair_values")
    rows = await cursor.fetchall()

    snapshots = [json.loads(row[0]) for row in rows]
    assert len(snapshots) == 3
    assert all(snapshot == prediction["inputs"] for snapshot in snapshots)


@pytest.mark.asyncio
async def test_record_from_stub_model(recorder, db_conn):
    prediction = _stub_model()
    await recorder.record_batch(prediction)

    cursor = await db_conn.execute("SELECT COUNT(*) FROM fair_values")
    count = (await cursor.fetchone())[0]
    assert count == 3
