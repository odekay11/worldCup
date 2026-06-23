from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite
import yaml

from soccer_bot.calibration.metrics import (
    calibration_pairs_from_resolved,
    compute_calibration,
    load_resolved_fair_values,
)
from soccer_bot.settlement.reconciler import settlement_pnl_cents

_DEFAULT_STARTING_CAPITAL_USD = 2000.0


@dataclass(frozen=True)
class GateConfig:
    ac1_arb_min_baskets: int
    ac1_prob_min_markets: int
    ac2_max_brier: float
    ac2_max_log_loss: float
    ac3_min_fill_ratio: float
    ac3_min_net_pnl_usd: float
    ac4_max_recon_usd: float
    ac4_max_recon_pct: float
    ac6_max_drawdown_pct: float
    ac7_live_pilot_max_usd: float
    required_fill_model: str


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    passed: bool
    detail: str


def load_gate_config(path: Path | str) -> GateConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("gates config must be a mapping")

    return GateConfig(
        ac1_arb_min_baskets=int(raw["ac1_arb_min_baskets"]),
        ac1_prob_min_markets=int(raw["ac1_prob_min_markets"]),
        ac2_max_brier=float(raw["ac2_max_brier"]),
        ac2_max_log_loss=float(raw["ac2_max_log_loss"]),
        ac3_min_fill_ratio=float(raw["ac3_min_fill_ratio"]),
        ac3_min_net_pnl_usd=float(raw["ac3_min_net_pnl_usd"]),
        ac4_max_recon_usd=float(raw["ac4_max_recon_usd"]),
        ac4_max_recon_pct=float(raw["ac4_max_recon_pct"]),
        ac6_max_drawdown_pct=float(raw["ac6_max_drawdown_pct"]),
        ac7_live_pilot_max_usd=float(raw["ac7_live_pilot_max_usd"]),
        required_fill_model=str(raw["required_fill_model"]).strip().lower(),
    )


def result_by_id(results: list[GateResult], gate_id: str) -> GateResult | None:
    for result in results:
        if result.gate_id == gate_id:
            return result
    return None


def _normalize_fill_model(fill_model: str) -> str:
    normalized = fill_model.strip().lower()
    if normalized == "touch":
        return "touch_cross"
    return normalized


def _position_won(side: str, ticker: str, outcome: str) -> bool:
    normalized_side = side.strip().lower()
    normalized_outcome = outcome.strip()
    suffix = ticker.rsplit("-", 1)[-1].upper()

    if suffix in {"H", "D", "A"}:
        if normalized_side == "yes":
            return suffix == normalized_outcome.upper()
        if normalized_side == "no":
            return suffix != normalized_outcome.upper()
        raise ValueError("side must be 'yes' or 'no'")

    outcome_lower = normalized_outcome.lower()
    if normalized_side == "yes":
        return outcome_lower == "yes"
    if normalized_side == "no":
        return outcome_lower == "no"
    raise ValueError("side must be 'yes' or 'no'")


async def _resolved_ticker_set(conn: aiosqlite.Connection) -> set[str]:
    cursor = await conn.execute("SELECT ticker FROM resolutions")
    rows = await cursor.fetchall()
    return {str(row[0]) for row in rows}


async def _count_resolved_arb_baskets(conn: aiosqlite.Connection) -> int:
    resolved_tickers = await _resolved_ticker_set(conn)
    cursor = await conn.execute(
        """
        SELECT reason_json
        FROM decisions
        WHERE strategy = 'arbitrage' AND action LIKE 'executed:%'
        """
    )
    rows = await cursor.fetchall()

    count = 0
    for (reason_json,) in rows:
        reason = json.loads(reason_json)
        legs = reason.get("legs", [])
        tickers = [str(leg["ticker"]) for leg in legs if "ticker" in leg]
        if tickers and all(ticker in resolved_tickers for ticker in tickers):
            count += 1
    return count


async def _paper_fill_metrics(conn: aiosqlite.Connection) -> tuple[float | None, float]:
    cursor = await conn.execute(
        """
        SELECT reason_json
        FROM decisions
        WHERE strategy = 'arbitrage' AND action = 'fill_metric'
        ORDER BY id
        """
    )
    rows = await cursor.fetchall()
    ratios: list[float] = []
    for (reason_json,) in rows:
        reason = json.loads(reason_json)
        ratio = reason.get("aggregate_fill_ratio", reason.get("fill_ratio"))
        if ratio is not None:
            ratios.append(float(ratio))

    if not ratios:
        return None, 0.0

    return sum(ratios) / len(ratios), float(ratios[-1])


async def _paper_net_pnl_usd(conn: aiosqlite.Connection) -> float:
    cursor = await conn.execute(
        """
        SELECT o.ticker, o.side, f.price_cents, f.qty, r.outcome
        FROM fills AS f
        INNER JOIN orders AS o ON o.id = f.order_id
        INNER JOIN resolutions AS r ON r.ticker = o.ticker
        WHERE o.mode = 'paper'
        ORDER BY r.settled_at, f.id
        """
    )
    rows = await cursor.fetchall()

    total_cents = 0
    for ticker, side, price_cents, qty, outcome in rows:
        won = _position_won(str(side), str(ticker), str(outcome))
        total_cents += settlement_pnl_cents(
            str(side),
            int(price_cents),
            int(qty),
            won,
        )
    return total_cents / 100.0


async def _max_drawdown_pct(
    conn: aiosqlite.Connection,
    *,
    starting_capital_usd: float = _DEFAULT_STARTING_CAPITAL_USD,
) -> float:
    cursor = await conn.execute(
        """
        SELECT r.settled_at, o.ticker, o.side, f.price_cents, f.qty, r.outcome
        FROM fills AS f
        INNER JOIN orders AS o ON o.id = f.order_id
        INNER JOIN resolutions AS r ON r.ticker = o.ticker
        WHERE o.mode = 'paper'
        ORDER BY r.settled_at, f.id
        """
    )
    rows = await cursor.fetchall()
    if not rows:
        return 0.0

    equity = starting_capital_usd
    peak = equity
    max_drawdown = 0.0

    current_settled_at: str | None = None
    step_pnl_cents = 0
    for settled_at, ticker, side, price_cents, qty, outcome in rows:
        settled_key = str(settled_at)
        if current_settled_at is not None and settled_key != current_settled_at:
            equity += step_pnl_cents / 100.0
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - equity) / peak)
            step_pnl_cents = 0
        current_settled_at = settled_key

        won = _position_won(str(side), str(ticker), str(outcome))
        step_pnl_cents += settlement_pnl_cents(
            str(side),
            int(price_cents),
            int(qty),
            won,
        )

    equity += step_pnl_cents / 100.0
    peak = max(peak, equity)
    if peak > 0:
        max_drawdown = max(max_drawdown, (peak - equity) / peak)

    return max_drawdown


async def _max_live_deployed_usd(conn: aiosqlite.Connection) -> float:
    cursor = await conn.execute(
        """
        SELECT COALESCE(SUM(price_cents * qty), 0)
        FROM orders
        WHERE mode = 'live' AND status = 'filled'
        """
    )
    row = await cursor.fetchone()
    total_cents = int(row[0]) if row is not None else 0
    return total_cents / 100.0


async def _pilot_recon_rows(conn: aiosqlite.Connection) -> list[dict[str, Any]]:
    cursor = await conn.execute(
        """
        SELECT reason_json
        FROM decisions
        WHERE action = 'pilot_recon'
        ORDER BY id
        """
    )
    rows = await cursor.fetchall()
    return [json.loads(reason_json) for (reason_json,) in rows]


async def evaluate_gates(
    conn: aiosqlite.Connection,
    config: GateConfig,
    *,
    fill_model: str,
) -> list[GateResult]:
    normalized_fill_model = _normalize_fill_model(fill_model)
    results: list[GateResult] = []

    fill_model_passed = normalized_fill_model == config.required_fill_model
    results.append(
        GateResult(
            gate_id="fill_model",
            passed=fill_model_passed,
            detail=(
                f"fill_model={normalized_fill_model} "
                f"(required={config.required_fill_model})"
            ),
        )
    )

    resolved_baskets = await _count_resolved_arb_baskets(conn)
    resolved_markets = len(await load_resolved_fair_values(conn))
    ac1_passed = (
        resolved_baskets >= config.ac1_arb_min_baskets
        and resolved_markets >= config.ac1_prob_min_markets
    )
    results.append(
        GateResult(
            gate_id="AC-1",
            passed=ac1_passed,
            detail=(
                f"resolved_baskets={resolved_baskets}/{config.ac1_arb_min_baskets}, "
                f"resolved_markets={resolved_markets}/{config.ac1_prob_min_markets}"
            ),
        )
    )

    fair_value_rows = await load_resolved_fair_values(conn)
    calibration_rows = calibration_pairs_from_resolved(fair_value_rows)
    calibration = compute_calibration(calibration_rows)
    brier = calibration["brier_score"]
    log_loss_score = calibration["log_loss"]
    ac2_passed = False
    if brier is not None and log_loss_score is not None:
        ac2_passed = (
            brier < config.ac2_max_brier and log_loss_score < config.ac2_max_log_loss
        )
    results.append(
        GateResult(
            gate_id="AC-2",
            passed=ac2_passed,
            detail=(
                f"brier={brier}, log_loss={log_loss_score} "
                f"(max_brier={config.ac2_max_brier}, max_log_loss={config.ac2_max_log_loss})"
            ),
        )
    )

    avg_fill_ratio, _ = await _paper_fill_metrics(conn)
    net_pnl_usd = await _paper_net_pnl_usd(conn)
    ac3_passed = (
        avg_fill_ratio is not None
        and avg_fill_ratio >= config.ac3_min_fill_ratio
        and net_pnl_usd > config.ac3_min_net_pnl_usd
    )
    fill_ratio_display = "n/a" if avg_fill_ratio is None else f"{avg_fill_ratio:.4f}"
    results.append(
        GateResult(
            gate_id="AC-3",
            passed=ac3_passed,
            detail=(
                f"fill_ratio={fill_ratio_display} (min={config.ac3_min_fill_ratio:.2f}), "
                f"net_pnl_usd={net_pnl_usd:.2f} (min>{config.ac3_min_net_pnl_usd:.2f})"
            ),
        )
    )

    recon_rows = await _pilot_recon_rows(conn)
    if not recon_rows:
        results.append(
            GateResult(
                gate_id="AC-4",
                passed=True,
                detail="no live pilot reconciliation data (stub pass)",
            )
        )
    else:
        recon_failures = 0
        for row in recon_rows:
            paper_pnl = float(row["paper_pnl_usd"])
            live_pnl = float(row["live_pnl_usd"])
            diff = abs(paper_pnl - live_pnl)
            threshold = max(
                config.ac4_max_recon_usd,
                config.ac4_max_recon_pct * abs(live_pnl),
            )
            if diff > threshold:
                recon_failures += 1
        results.append(
            GateResult(
                gate_id="AC-4",
                passed=recon_failures == 0,
                detail=f"pilot_recon_rows={len(recon_rows)}, failures={recon_failures}",
            )
        )

    max_drawdown = await _max_drawdown_pct(conn)
    ac6_passed = max_drawdown <= config.ac6_max_drawdown_pct
    results.append(
        GateResult(
            gate_id="AC-6",
            passed=ac6_passed,
            detail=(
                f"max_drawdown={max_drawdown:.4f} "
                f"(max={config.ac6_max_drawdown_pct:.2f})"
            ),
        )
    )

    live_deployed = await _max_live_deployed_usd(conn)
    ac7_passed = live_deployed <= config.ac7_live_pilot_max_usd
    results.append(
        GateResult(
            gate_id="AC-7",
            passed=ac7_passed,
            detail=(
                f"live_deployed_usd={live_deployed:.2f} "
                f"(max={config.ac7_live_pilot_max_usd:.2f})"
            ),
        )
    )

    return results
