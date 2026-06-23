from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from soccer_bot.adapters.statsbomb_loader import load_xg_priors, seed_elo_ratings
from soccer_bot.persistence.db import init_db
from soccer_bot.strategies.probability.adapter import (
    FixtureBinding,
    FixtureBoundMatchResultModel,
    binding_from_fixture_map,
    fair_value_inputs_to_prediction,
    tickers_by_outcome,
)
from soccer_bot.strategies.probability.match_result import MatchResultModel
from soccer_bot.strategies.probability.recorder import FairValueRecorder

FIXED_NOW = datetime(2026, 6, 23, 15, 0, 0, tzinfo=UTC)
STATSBOMB_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "statsbomb_sample.json"

TICKERS = [
    "KXMATCH-USA-ENG-H",
    "KXMATCH-USA-ENG-D",
    "KXMATCH-USA-ENG-A",
]


def _model() -> MatchResultModel:
    elos = seed_elo_ratings(load_xg_priors(STATSBOMB_FIXTURE))
    return MatchResultModel(elos)


def test_tickers_by_outcome_maps_h_d_a() -> None:
    assert tickers_by_outcome(TICKERS) == {
        "home": "KXMATCH-USA-ENG-H",
        "draw": "KXMATCH-USA-ENG-D",
        "away": "KXMATCH-USA-ENG-A",
    }


def test_tickers_by_outcome_requires_all_three_suffixes() -> None:
    with pytest.raises(ValueError, match="one each"):
        tickers_by_outcome(["KXMATCH-USA-ENG-H", "KXMATCH-USA-ENG-D"])


def test_binding_from_fixture_map_orders_tickers() -> None:
    binding = binding_from_fixture_map(
        1234567,
        list(reversed(TICKERS)),
        home_team="England",
        away_team="USA",
    )
    assert binding.fixture_id == 1234567
    assert binding.home_team == "England"
    assert binding.away_team == "USA"
    assert binding.tickers == tuple(TICKERS)


def test_fair_value_inputs_to_prediction_maps_probs_and_snapshot() -> None:
    model = _model()
    inputs = model.predict_1x2(1234567, "England", "USA")
    prediction = fair_value_inputs_to_prediction(
        inputs,
        tickers_by_outcome(TICKERS),
        timestamp=FIXED_NOW.isoformat(),
    )

    assert prediction["home"] == "KXMATCH-USA-ENG-H"
    assert prediction["draw"] == "KXMATCH-USA-ENG-D"
    assert prediction["away"] == "KXMATCH-USA-ENG-A"
    assert prediction["probs"]["home"] == pytest.approx(inputs.probabilities.home_win)
    assert prediction["probs"]["draw"] == pytest.approx(inputs.probabilities.draw)
    assert prediction["probs"]["away"] == pytest.approx(inputs.probabilities.away_win)
    assert prediction["inputs"]["fixture_id"] == 1234567
    assert prediction["inputs"]["home_team"] == "England"
    assert prediction["inputs"]["timestamp"] == FIXED_NOW.isoformat()


def test_fixture_bound_model_predict_returns_recorder_shape() -> None:
    binding = FixtureBinding(
        fixture_id=1234567,
        home_team="England",
        away_team="USA",
        tickers=tuple(TICKERS),
    )
    adapted = FixtureBoundMatchResultModel(
        _model(),
        {1234567: binding},
        now_provider=lambda: FIXED_NOW,
    )

    prediction = adapted.predict(1234567)

    assert set(prediction["probs"]) == {"home", "draw", "away"}
    assert sum(prediction["probs"].values()) == pytest.approx(1.0)
    assert prediction["inputs"]["home_elo"] > prediction["inputs"]["away_elo"]


def test_fixture_bound_model_unknown_fixture_raises() -> None:
    adapted = FixtureBoundMatchResultModel(_model(), {})
    with pytest.raises(KeyError, match="no fixture binding"):
        adapted.predict(999)


@pytest.mark.asyncio
async def test_fixture_bound_model_records_via_recorder(tmp_path) -> None:
    binding = FixtureBinding(
        fixture_id=1234567,
        home_team="England",
        away_team="USA",
        tickers=tuple(TICKERS),
    )
    adapted = FixtureBoundMatchResultModel(
        _model(),
        {1234567: binding},
        now_provider=lambda: FIXED_NOW,
    )
    conn = await init_db(tmp_path / "adapter.db")
    recorder = FairValueRecorder(conn, now_provider=lambda: FIXED_NOW)

    await recorder.record_batch(adapted.predict(1234567))

    cursor = await conn.execute("SELECT ticker, p_fair, inputs_json FROM fair_values ORDER BY ticker")
    rows = await cursor.fetchall()
    await conn.close()

    assert len(rows) == 3
    snapshot = json.loads(rows[0][2])
    assert snapshot["fixture_id"] == 1234567
    assert all(json.loads(row[2]) == snapshot for row in rows)
