from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

import aiosqlite

from soccer_bot.gates.evaluator import evaluate_gates, load_gate_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate trading gates.")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("data/bot.db"),
        help="SQLite database path.",
    )
    parser.add_argument(
        "--gates",
        type=Path,
        default=Path("config/gates.yaml"),
        help="Gate thresholds YAML path.",
    )
    parser.add_argument(
        "--fill-model",
        default="queue_aware",
        choices=("touch_cross", "queue_aware", "touch"),
        help="Paper fill model used for sensitivity evaluation.",
    )
    return parser


async def _run(db_path: Path, gates_path: Path, fill_model: str) -> int:
    config = load_gate_config(gates_path)
    conn = await aiosqlite.connect(db_path)
    try:
        results = await evaluate_gates(conn, config, fill_model=fill_model)
    finally:
        await conn.close()

    all_passed = True
    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"{result.gate_id}: {status} — {result.detail}")
        if not result.passed:
            all_passed = False

    return 0 if all_passed else 1


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return asyncio.run(_run(args.db, args.gates, args.fill_model))


if __name__ == "__main__":
    raise SystemExit(main())
