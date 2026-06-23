from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from soccer_bot.gates.evaluator import (
    GateConfig,
    evaluate_gates,
    load_gate_config,
    result_by_id,
)


def _default_config() -> GateConfig:
    return GateConfig(
        ac1_arb_min_baskets=20,
        ac1_prob_min_markets=50,
        ac2_max_brier=0.22,
        ac2_max_log_loss=0.65,
        ac3_min_fill_ratio=0.70,
        ac3_min_net_pnl_usd=0.0,
        ac4_max_recon_usd=5.0,
        ac4_max_recon_pct=0.02,
        ac6_max_drawdown_pct=0.15,
        ac7_live_pilot_max_usd=200.0,
        required_fill_model="queue_aware",
    )


def test_load_gate_config_reads_yaml(tmp_path: Path) -> None:
    gates_path = tmp_path / "gates.yaml"
    gates_path.write_text(
        yaml.dump(
            {
                "ac1_arb_min_baskets": 3,
                "ac1_prob_min_markets": 4,
                "ac2_max_brier": 0.25,
                "ac2_max_log_loss": 0.7,
                "ac3_min_fill_ratio": 0.6,
                "ac3_min_net_pnl_usd": 1.0,
                "ac4_max_recon_usd": 6.0,
                "ac4_max_recon_pct": 0.03,
                "ac6_max_drawdown_pct": 0.2,
                "ac7_live_pilot_max_usd": 150.0,
                "required_fill_model": "touch_cross",
            }
        ),
        encoding="utf-8",
    )

    config = load_gate_config(gates_path)

    assert config.ac1_arb_min_baskets == 3
    assert config.ac1_prob_min_markets == 4
    assert config.required_fill_model == "touch_cross"


@pytest.mark.asyncio
async def test_fill_model_gate_fails_when_not_queue_aware(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db

    conn = await init_db(tmp_path / "bot.db")
    try:
        results = await evaluate_gates(conn, _default_config(), fill_model="touch_cross")
    finally:
        await conn.close()

    fill_model = result_by_id(results, "fill_model")
    assert fill_model is not None
    assert fill_model.passed is False


@pytest.mark.asyncio
async def test_ac1_fails_with_insufficient_history(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db

    conn = await init_db(tmp_path / "bot.db")
    try:
        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac1 = result_by_id(results, "AC-1")
    assert ac1 is not None
    assert ac1.passed is False


@pytest.mark.asyncio
async def test_ac1_passes_with_resolved_baskets_and_markets(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_decision, insert_fair_value, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    config = _default_config()
    config = GateConfig(
        ac1_arb_min_baskets=2,
        ac1_prob_min_markets=2,
        ac2_max_brier=config.ac2_max_brier,
        ac2_max_log_loss=config.ac2_max_log_loss,
        ac3_min_fill_ratio=config.ac3_min_fill_ratio,
        ac3_min_net_pnl_usd=config.ac3_min_net_pnl_usd,
        ac4_max_recon_usd=config.ac4_max_recon_usd,
        ac4_max_recon_pct=config.ac4_max_recon_pct,
        ac6_max_drawdown_pct=config.ac6_max_drawdown_pct,
        ac7_live_pilot_max_usd=config.ac7_live_pilot_max_usd,
        required_fill_model=config.required_fill_model,
    )

    try:
        for index in range(2):
            ticker_a = f"KXMATCH-A{index}-H"
            ticker_b = f"KXMATCH-A{index}-D"
            await insert_decision(
                conn,
                {
                    "strategy": "arbitrage",
                    "ticker": f"SRC-{index}",
                    "action": "executed:complete",
                    "reason_json": json.dumps(
                        {
                            "legs": [
                                {"ticker": ticker_a, "side": "yes", "price_cents": 45},
                                {"ticker": ticker_b, "side": "yes", "price_cents": 45},
                            ]
                        }
                    ),
                    "created_at": f"2026-06-2{index}T10:00:00Z",
                },
            )
            for ticker in (ticker_a, ticker_b):
                await insert_resolution(
                    conn,
                    {
                        "ticker": ticker,
                        "outcome": "H",
                        "settled_at": f"2026-06-2{index}T20:00:00Z",
                    },
                )

        for index in range(2):
            ticker = f"KXMATCH-P{index}-H"
            await insert_fair_value(
                conn,
                {
                    "ticker": ticker,
                    "p_fair": 0.55,
                    "inputs_json": "{}",
                    "created_at": f"2026-06-2{index}T10:00:00Z",
                },
            )
            await insert_resolution(
                conn,
                {
                    "ticker": ticker,
                    "outcome": "yes",
                    "settled_at": f"2026-06-2{index}T20:00:00Z",
                },
            )

        results = await evaluate_gates(conn, config, fill_model="queue_aware")
    finally:
        await conn.close()

    ac1 = result_by_id(results, "AC-1")
    assert ac1 is not None
    assert ac1.passed is True


@pytest.mark.asyncio
async def test_ac2_passes_with_match_result_outcomes(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fair_value, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    try:
        ticker = "KXMATCH-USA-ENG-H"
        await insert_fair_value(
            conn,
            {
                "ticker": ticker,
                "p_fair": 0.8,
                "inputs_json": "{}",
                "created_at": "2026-06-21T10:00:00Z",
            },
        )
        await insert_resolution(
            conn,
            {
                "ticker": ticker,
                "outcome": "H",
                "settled_at": "2026-06-22T20:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac2 = result_by_id(results, "AC-2")
    assert ac2 is not None
    assert ac2.passed is True


@pytest.mark.asyncio
async def test_ac2_fails_when_brier_too_high(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fair_value, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    try:
        for index in range(4):
            ticker = f"KXMATCH-CAL-{index}"
            await insert_fair_value(
                conn,
                {
                    "ticker": ticker,
                    "p_fair": 0.9,
                    "inputs_json": "{}",
                    "created_at": "2026-06-21T10:00:00Z",
                },
            )
            await insert_resolution(
                conn,
                {
                    "ticker": ticker,
                    "outcome": "no",
                    "settled_at": "2026-06-22T20:00:00Z",
                },
            )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac2 = result_by_id(results, "AC-2")
    assert ac2 is not None
    assert ac2.passed is False


@pytest.mark.asyncio
async def test_ac2_passes_with_well_calibrated_forecasts(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fair_value, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    pairs = [
        (0.8, "yes"),
        (0.8, "yes"),
        (0.2, "no"),
        (0.2, "no"),
        (0.6, "yes"),
        (0.4, "no"),
    ]
    try:
        for index, (p_fair, outcome) in enumerate(pairs):
            ticker = f"KXMATCH-GOOD-{index}"
            await insert_fair_value(
                conn,
                {
                    "ticker": ticker,
                    "p_fair": p_fair,
                    "inputs_json": "{}",
                    "created_at": "2026-06-21T10:00:00Z",
                },
            )
            await insert_resolution(
                conn,
                {
                    "ticker": ticker,
                    "outcome": outcome,
                    "settled_at": "2026-06-22T20:00:00Z",
                },
            )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac2 = result_by_id(results, "AC-2")
    assert ac2 is not None
    assert ac2.passed is True


@pytest.mark.asyncio
async def test_ac3_fails_when_fill_ratio_low(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_decision

    conn = await init_db(tmp_path / "bot.db")
    try:
        await insert_decision(
            conn,
            {
                "strategy": "arbitrage",
                "ticker": "SRC-1",
                "action": "fill_metric",
                "reason_json": json.dumps(
                    {
                        "basket_id": "b1",
                        "filled_legs": 1,
                        "total_legs": 2,
                        "fill_ratio": 0.5,
                        "aggregate_fill_ratio": 0.5,
                    }
                ),
                "created_at": "2026-06-22T10:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac3 = result_by_id(results, "AC-3")
    assert ac3 is not None
    assert ac3.passed is False


@pytest.mark.asyncio
async def test_ac3_passes_with_fill_ratio_and_positive_pnl(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_decision, insert_fill, insert_order, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    try:
        await insert_decision(
            conn,
            {
                "strategy": "arbitrage",
                "ticker": "SRC-1",
                "action": "fill_metric",
                "reason_json": json.dumps(
                    {
                        "basket_id": "b1",
                        "filled_legs": 2,
                        "total_legs": 2,
                        "fill_ratio": 1.0,
                        "aggregate_fill_ratio": 1.0,
                    }
                ),
                "created_at": "2026-06-22T10:00:00Z",
            },
        )

        order_id = await insert_order(
            conn,
            {
                "client_order_id": "paper-1",
                "ticker": "KXMATCH-WIN-H",
                "side": "yes",
                "price_cents": 40,
                "qty": 10,
                "status": "filled",
                "mode": "paper",
                "created_at": "2026-06-22T10:00:00Z",
            },
        )
        await insert_fill(
            conn,
            {
                "order_id": order_id,
                "qty": 10,
                "price_cents": 40,
                "filled_at": "2026-06-22T10:00:01Z",
            },
        )
        await insert_resolution(
            conn,
            {
                "ticker": "KXMATCH-WIN-H",
                "outcome": "H",
                "settled_at": "2026-06-23T20:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac3 = result_by_id(results, "AC-3")
    assert ac3 is not None
    assert ac3.passed is True


@pytest.mark.asyncio
async def test_ac4_passes_stub_when_no_live_pilot_data(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db

    conn = await init_db(tmp_path / "bot.db")
    try:
        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac4 = result_by_id(results, "AC-4")
    assert ac4 is not None
    assert ac4.passed is True
    assert "stub" in ac4.detail.lower() or "no live pilot" in ac4.detail.lower()


@pytest.mark.asyncio
async def test_ac4_fails_when_reconciliation_exceeds_threshold(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_decision

    conn = await init_db(tmp_path / "bot.db")
    try:
        await insert_decision(
            conn,
            {
                "strategy": "live_pilot",
                "ticker": "pilot",
                "action": "pilot_recon",
                "reason_json": json.dumps(
                    {
                        "paper_pnl_usd": 100.0,
                        "live_pnl_usd": 110.0,
                    }
                ),
                "created_at": "2026-06-22T10:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac4 = result_by_id(results, "AC-4")
    assert ac4 is not None
    assert ac4.passed is False


@pytest.mark.asyncio
async def test_ac6_fails_when_drawdown_exceeds_limit(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_fill, insert_order, insert_resolution

    conn = await init_db(tmp_path / "bot.db")
    try:
        order_id = await insert_order(
            conn,
            {
                "client_order_id": "paper-loss",
                "ticker": "KXMATCH-LOSS-H",
                "side": "yes",
                "price_cents": 50,
                "qty": 700,
                "status": "filled",
                "mode": "paper",
                "created_at": "2026-06-20T10:00:00Z",
            },
        )
        await insert_fill(
            conn,
            {
                "order_id": order_id,
                "qty": 700,
                "price_cents": 50,
                "filled_at": "2026-06-20T10:00:01Z",
            },
        )
        await insert_resolution(
            conn,
            {
                "ticker": "KXMATCH-LOSS-H",
                "outcome": "A",
                "settled_at": "2026-06-21T20:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac6 = result_by_id(results, "AC-6")
    assert ac6 is not None
    assert ac6.passed is False


@pytest.mark.asyncio
async def test_ac7_fails_when_live_deployed_exceeds_cap(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_order

    conn = await init_db(tmp_path / "bot.db")
    try:
        await insert_order(
            conn,
            {
                "client_order_id": "live-1",
                "ticker": "KXMATCH-LIVE-H",
                "side": "yes",
                "price_cents": 50,
                "qty": 500,
                "status": "filled",
                "mode": "live",
                "created_at": "2026-06-22T10:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac7 = result_by_id(results, "AC-7")
    assert ac7 is not None
    assert ac7.passed is False


@pytest.mark.asyncio
async def test_ac7_passes_when_live_deployed_within_cap(tmp_path: Path) -> None:
    from soccer_bot.persistence.db import init_db
    from soccer_bot.persistence.writers import insert_order

    conn = await init_db(tmp_path / "bot.db")
    try:
        await insert_order(
            conn,
            {
                "client_order_id": "live-1",
                "ticker": "KXMATCH-LIVE-H",
                "side": "yes",
                "price_cents": 50,
                "qty": 300,
                "status": "filled",
                "mode": "live",
                "created_at": "2026-06-22T10:00:00Z",
            },
        )

        results = await evaluate_gates(conn, _default_config(), fill_model="queue_aware")
    finally:
        await conn.close()

    ac7 = result_by_id(results, "AC-7")
    assert ac7 is not None
    assert ac7.passed is True


def test_evaluate_gates_script_main_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import importlib.util
    import sys

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_gates.py"
    spec = importlib.util.spec_from_file_location("evaluate_gates_script", script_path)
    assert spec is not None and spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    sys.modules["evaluate_gates_script"] = script
    spec.loader.exec_module(script)

    gates_path = tmp_path / "gates.yaml"
    gates_path.write_text(Path("config/gates.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    db_path = tmp_path / "bot.db"

    async def _init_empty_db() -> None:
        from soccer_bot.persistence.db import init_db

        conn = await init_db(db_path)
        await conn.close()

    asyncio.run(_init_empty_db())

    monkeypatch.setattr(
        "sys.argv",
        [
            "evaluate_gates.py",
            "--db",
            str(db_path),
            "--gates",
            str(gates_path),
            "--fill-model",
            "queue_aware",
        ],
    )

    assert script.main() == 1
