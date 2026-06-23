from __future__ import annotations

import math

import pytest

from soccer_bot.calibration.metrics import (
    binary_contract_outcome,
    brier_score,
    calibration_pairs_from_resolved,
    compute_calibration,
    load_resolved_fair_values,
    log_loss,
    reliability_bins,
)


def test_binary_contract_outcome_maps_match_result_suffixes() -> None:
    assert binary_contract_outcome("KXMATCH-USA-ENG-H", "H") == "yes"
    assert binary_contract_outcome("KXMATCH-USA-ENG-H", "A") == "no"
    assert binary_contract_outcome("KXMATCH-USA-ENG-D", "D") == "yes"


def test_calibration_pairs_from_resolved_accepts_match_outcomes() -> None:
    rows = [
        ("KXMATCH-USA-ENG-H", 0.6, "H"),
        ("KXMATCH-USA-ENG-A", 0.2, "H"),
    ]
    pairs = calibration_pairs_from_resolved(rows)
    result = compute_calibration(pairs)
    assert result["n_samples"] == 2
    assert result["brier_score"] is not None


def test_brier_score_perfect_predictions() -> None:
    predictions = [1.0, 0.0, 1.0, 0.0]
    outcomes = [1, 0, 1, 0]
    assert brier_score(predictions, outcomes) == 0.0


def test_brier_score_all_wrong() -> None:
    predictions = [0.9, 0.9, 0.1, 0.1]
    outcomes = [0, 0, 1, 1]
    assert brier_score(predictions, outcomes) == pytest.approx(0.81)


def test_brier_score_empty_raises() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        brier_score([], [])


def test_brier_score_length_mismatch_raises() -> None:
    with pytest.raises(ValueError, match="same length"):
        brier_score([0.5], [0, 1])


def test_log_loss_perfect_predictions() -> None:
    predictions = [0.99, 0.01, 0.99, 0.01]
    outcomes = [1, 0, 1, 0]
    score = log_loss(predictions, outcomes)
    assert score < 0.05


def test_log_loss_clips_extreme_predictions() -> None:
    predictions = [1.0, 0.0]
    outcomes = [1, 0]
    score = log_loss(predictions, outcomes)
    assert math.isfinite(score)


def test_log_loss_empty_raises() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        log_loss([], [])


def test_reliability_bins_structure() -> None:
    predictions = [0.1, 0.2, 0.8, 0.9]
    outcomes = [0, 0, 1, 1]
    bins = reliability_bins(predictions, outcomes, n_bins=10)

    assert len(bins) == 10
    for entry in bins:
        assert set(entry) == {"mean_predicted", "mean_observed", "count"}

    assert bins[1]["count"] == 1
    assert bins[1]["mean_predicted"] == pytest.approx(0.1)
    assert bins[1]["mean_observed"] == pytest.approx(0.0)
    assert bins[2]["count"] == 1
    assert bins[2]["mean_predicted"] == pytest.approx(0.2)
    assert bins[8]["count"] == 1
    assert bins[8]["mean_predicted"] == pytest.approx(0.8)
    assert bins[8]["mean_observed"] == pytest.approx(1.0)
    assert bins[9]["count"] == 1
    assert bins[9]["mean_predicted"] == pytest.approx(0.9)
    assert bins[9]["mean_observed"] == pytest.approx(1.0)


def test_reliability_bins_empty() -> None:
    assert reliability_bins([], [], n_bins=10) == []


def test_compute_calibration_aggregates_metrics() -> None:
    rows = [
        (0.8, "yes"),
        (0.8, "yes"),
        (0.2, "no"),
        (0.2, "no"),
    ]
    result = compute_calibration(rows)

    assert result["n_samples"] == 4
    assert result["brier_score"] == pytest.approx(0.04)
    assert result["log_loss"] < 0.5
    assert len(result["reliability_bins"]) == 10


def test_compute_calibration_empty() -> None:
    result = compute_calibration([])

    assert result["n_samples"] == 0
    assert result["brier_score"] is None
    assert result["log_loss"] is None
    assert result["reliability_bins"] == []


def test_well_calibrated_beats_random_brier() -> None:
    """AC-2 reference: calibrated forecasts should score Brier < 0.22."""
    well_calibrated = [
        (0.8, "yes"),
        (0.8, "yes"),
        (0.2, "no"),
        (0.2, "no"),
        (0.6, "yes"),
        (0.4, "no"),
        (0.7, "yes"),
        (0.3, "no"),
        (0.55, "yes"),
        (0.45, "no"),
    ]
    poorly_calibrated = [
        (0.9, "no"),
        (0.9, "no"),
        (0.1, "yes"),
        (0.1, "yes"),
        (0.85, "no"),
        (0.15, "yes"),
        (0.95, "no"),
        (0.05, "yes"),
        (0.92, "no"),
        (0.08, "yes"),
    ]

    good = compute_calibration(well_calibrated)
    bad = compute_calibration(poorly_calibrated)

    assert good["brier_score"] is not None
    assert bad["brier_score"] is not None
    assert good["brier_score"] < 0.22
    assert bad["brier_score"] > 0.22
    assert good["brier_score"] < bad["brier_score"]


@pytest.mark.asyncio
async def test_load_resolved_fair_values_uses_latest_before_settlement(tmp_path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fair_value, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    try:
        ticker = "KXMATCH-USA-ENG-H"
        await insert_fair_value(
            conn,
            {
                "ticker": ticker,
                "p_fair": 0.4,
                "inputs_json": "{}",
                "created_at": "2026-06-20T10:00:00Z",
            },
        )
        await insert_fair_value(
            conn,
            {
                "ticker": ticker,
                "p_fair": 0.55,
                "inputs_json": "{}",
                "created_at": "2026-06-21T10:00:00Z",
            },
        )
        await insert_fair_value(
            conn,
            {
                "ticker": ticker,
                "p_fair": 0.99,
                "inputs_json": "{}",
                "created_at": "2026-06-23T10:00:00Z",
            },
        )
        await insert_resolution(
            conn,
            {
                "ticker": ticker,
                "outcome": "yes",
                "settled_at": "2026-06-22T20:00:00Z",
            },
        )

        rows = await load_resolved_fair_values(conn)
    finally:
        await conn.close()

    assert rows == [(ticker, 0.55, "yes")]


@pytest.mark.asyncio
async def test_load_resolved_fair_values_ignores_unresolved(tmp_path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fair_value, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    try:
        await insert_fair_value(
            conn,
            {
                "ticker": "KXMATCH-A",
                "p_fair": 0.6,
                "inputs_json": "{}",
                "created_at": "2026-06-21T10:00:00Z",
            },
        )
        await insert_fair_value(
            conn,
            {
                "ticker": "KXMATCH-B",
                "p_fair": 0.3,
                "inputs_json": "{}",
                "created_at": "2026-06-21T10:00:00Z",
            },
        )
        await insert_resolution(
            conn,
            {
                "ticker": "KXMATCH-A",
                "outcome": "no",
                "settled_at": "2026-06-22T20:00:00Z",
            },
        )

        rows = await load_resolved_fair_values(conn)
    finally:
        await conn.close()

    assert rows == [("KXMATCH-A", 0.6, "no")]
