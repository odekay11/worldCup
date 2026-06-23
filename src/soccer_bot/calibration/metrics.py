from __future__ import annotations

import math
from typing import Any

import aiosqlite

_LOG_EPSILON = 1e-15
_MATCH_SUFFIXES = frozenset({"H", "D", "A"})


def binary_contract_outcome(ticker: str, resolution_outcome: str) -> str:
    """Map a resolution outcome to whether the YES contract on ``ticker`` won."""
    normalized = resolution_outcome.strip().lower()
    if normalized in {"yes", "no"}:
        return normalized

    suffix = ticker.rsplit("-", 1)[-1].upper()
    winning = resolution_outcome.strip().upper()
    if suffix in _MATCH_SUFFIXES:
        return "yes" if suffix == winning else "no"
    raise ValueError(f"unsupported resolution outcome for {ticker!r}: {resolution_outcome!r}")


def calibration_pairs_from_resolved(
    rows: list[tuple[str, float, str]],
) -> list[tuple[float, str]]:
    return [
        (p_fair, binary_contract_outcome(ticker, outcome))
        for ticker, p_fair, outcome in rows
    ]


def _validate_pairs(predictions: list[float], outcomes: list[int]) -> None:
    if len(predictions) != len(outcomes):
        raise ValueError("predictions and outcomes must have the same length")
    if not predictions:
        raise ValueError("predictions and outcomes must be non-empty")


def _clip_probability(probability: float, epsilon: float = _LOG_EPSILON) -> float:
    return min(max(probability, epsilon), 1.0 - epsilon)


def _outcome_to_int(outcome: str) -> int:
    normalized = outcome.strip().lower()
    if normalized == "yes":
        return 1
    if normalized == "no":
        return 0
    raise ValueError(f"unsupported outcome: {outcome!r}")


def brier_score(predictions: list[float], outcomes: list[int]) -> float:
    _validate_pairs(predictions, outcomes)
    return sum((prediction - outcome) ** 2 for prediction, outcome in zip(predictions, outcomes, strict=True)) / len(
        predictions
    )


def log_loss(predictions: list[float], outcomes: list[int], *, epsilon: float = _LOG_EPSILON) -> float:
    _validate_pairs(predictions, outcomes)
    total = 0.0
    for prediction, outcome in zip(predictions, outcomes, strict=True):
        clipped = _clip_probability(prediction, epsilon)
        if outcome == 1:
            total -= math.log(clipped)
        else:
            total -= math.log(1.0 - clipped)
    return total / len(predictions)


def reliability_bins(
    predictions: list[float],
    outcomes: list[int],
    *,
    n_bins: int = 10,
) -> list[dict[str, float | int | None]]:
    if len(predictions) != len(outcomes):
        raise ValueError("predictions and outcomes must have the same length")
    if not predictions:
        return []

    bins: list[dict[str, list[float] | list[int] | int]] = [
        {"predictions": [], "outcomes": [], "count": 0} for _ in range(n_bins)
    ]

    for prediction, outcome in zip(predictions, outcomes, strict=True):
        if prediction >= 1.0:
            index = n_bins - 1
        else:
            index = min(int(prediction * n_bins), n_bins - 1)
        bucket = bins[index]
        bucket["predictions"].append(prediction)
        bucket["outcomes"].append(outcome)
        bucket["count"] += 1

    result: list[dict[str, float | int | None]] = []
    for bucket in bins:
        predictions_in_bin = bucket["predictions"]
        outcomes_in_bin = bucket["outcomes"]
        count = bucket["count"]
        if count == 0:
            result.append({"mean_predicted": None, "mean_observed": None, "count": 0})
            continue
        mean_predicted = sum(predictions_in_bin) / count
        mean_observed = sum(outcomes_in_bin) / count
        result.append(
            {
                "mean_predicted": mean_predicted,
                "mean_observed": mean_observed,
                "count": count,
            }
        )
    return result


def compute_calibration(rows: list[tuple[float, str]]) -> dict[str, Any]:
    """Calibrate ``p_fair`` against binary yes/no contract outcomes."""
    if not rows:
        return {
            "brier_score": None,
            "log_loss": None,
            "reliability_bins": [],
            "n_samples": 0,
        }

    predictions = [row[0] for row in rows]
    outcomes = [_outcome_to_int(row[1]) for row in rows]
    return {
        "brier_score": brier_score(predictions, outcomes),
        "log_loss": log_loss(predictions, outcomes),
        "reliability_bins": reliability_bins(predictions, outcomes),
        "n_samples": len(rows),
    }


async def load_resolved_fair_values(conn: aiosqlite.Connection) -> list[tuple[str, float, str]]:
    cursor = await conn.execute(
        """
        WITH latest_fair_values AS (
            SELECT
                fv.ticker,
                fv.p_fair,
                r.outcome,
                ROW_NUMBER() OVER (
                    PARTITION BY fv.ticker
                    ORDER BY fv.created_at DESC, fv.id DESC
                ) AS row_num
            FROM resolutions AS r
            INNER JOIN fair_values AS fv
                ON fv.ticker = r.ticker
               AND fv.created_at <= r.settled_at
        )
        SELECT ticker, p_fair, outcome
        FROM latest_fair_values
        WHERE row_num = 1
        ORDER BY ticker
        """
    )
    rows = await cursor.fetchall()
    return [(str(ticker), float(p_fair), str(outcome)) for ticker, p_fair, outcome in rows]
