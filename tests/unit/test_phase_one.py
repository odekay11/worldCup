"""Phase 0 foundation exit-criteria tests (implementation plan "Phase 0").

Validates the first delivered phase:
- WebSocket order books update in memory and SQLite
- Paper broker simulates fills via ExecutionEngine
- TRADING_MODE paper|live toggle routes execution correctly
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import pytest

from soccer_bot.config import Settings
from soccer_bot.execution.engine import ExecutionEngine
from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.main import run


def _settings(*, trading_mode: str = "paper") -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
        trading_mode=trading_mode,
    )


def _write_main_config(path: Path, *, db_path: Path, snapshot_flush_sec: float = 0.05) -> None:
    path.write_text(
        "\n".join(
            [
                "paper:",
                "  fill_model: touch_cross",
                "subscription:",
                "  tier1_max_tickers: 50",
                "  tier1_hours_before_kickoff: 24",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
                f"  snapshot_flush_sec: {snapshot_flush_sec}",
            ]
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_phase_one_ws_updates_books_in_memory_and_db(tmp_path: Path) -> None:
    class _FakeWsClient:
        def __init__(self, _settings: Settings, store: object) -> None:
            self._store = store
            self.connected = False
            self.closed = False
            self.subscribed: list[str] = []
            self._snapshot_applied = False

        async def connect(self) -> None:
            self.connected = True

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            self.subscribed = list(tickers)

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            if not self._snapshot_applied:
                self._snapshot_applied = True
                self._store.apply_snapshot(
                    {
                        "ticker": "KXMATCH-TEST",
                        "seq": 100,
                        "yes": [{"price": 47, "size": 100}],
                        "no": [{"price": 52, "size": 80}],
                    }
                )
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            self.closed = True

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return [
            {
                "ticker": "KXMATCH-TEST",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "Test Market",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            }
        ]

    config_path = tmp_path / "test-config.yaml"
    db_path = tmp_path / "bot.db"
    _write_main_config(config_path, db_path=db_path, snapshot_flush_sec=0.05)

    def _ws_factory(settings: Settings, store: object) -> _FakeWsClient:
        return _FakeWsClient(settings, store)

    await run(
        config_path=config_path,
        settings=_settings(),
        ws_client_factory=_ws_factory,
        rest_list_markets=_mock_rest,
        run_duration_sec=0.15,
        now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
    )

    conn = await aiosqlite.connect(db_path)
    try:
        cursor = await conn.execute(
            "SELECT ticker, seq, book_json FROM market_snapshots ORDER BY id DESC LIMIT 1"
        )
        row = await cursor.fetchone()
    finally:
        await conn.close()

    assert row is not None, "expected at least one market snapshot persisted to SQLite"
    ticker, seq, book_json = row
    assert ticker == "KXMATCH-TEST"
    assert seq == 100
    book = json.loads(book_json)
    assert book["yes_bids"][0]["price_cents"] == 47
    assert book["no_bids"][0]["price_cents"] == 52


@pytest.mark.asyncio
async def test_phase_one_paper_broker_simulates_fill_via_execution_engine() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    engine = ExecutionEngine(_settings(trading_mode="paper"), broker)

    order = await engine.place_limit("KXMATCH-TEST", side="yes", price_cents=45, qty=10)
    broker.on_book_update("KXMATCH-TEST", yes_ask=44)

    assert order.status == "filled"
    assert broker.position("KXMATCH-TEST").qty == 10


@pytest.mark.asyncio
async def test_phase_one_trading_mode_live_rejects_execution() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    engine = ExecutionEngine(_settings(trading_mode="live"), broker)

    with pytest.raises(RuntimeError, match="Live trading requires"):
        await engine.place_limit("KXMATCH-TEST", side="yes", price_cents=45, qty=1)


@pytest.mark.asyncio
async def test_phase_one_main_wires_execution_engine(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    class _FakeWsClient:
        def __init__(self, _settings: Settings, _store: object) -> None:
            self.connected = False

        async def connect(self) -> None:
            self.connected = True

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            return None

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            return None

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return []

    config_path = tmp_path / "test-config.yaml"
    db_path = tmp_path / "bot.db"
    _write_main_config(config_path, db_path=db_path)

    with caplog.at_level("INFO"):
        await run(
            config_path=config_path,
            settings=_settings(),
            ws_client_factory=lambda s, store: _FakeWsClient(s, store),
            rest_list_markets=_mock_rest,
            run_duration_sec=0.02,
            now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        )

    assert any(
        "ExecutionEngine and PaperBroker initialized" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_main_loop_feeds_ws_books_to_paper_broker_and_completes_complementary_arb(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from soccer_bot.market_graph.models import MarketGraph

    class _FakeWsClient:
        def __init__(self, _settings: Settings, store: object) -> None:
            self._store = store
            self._snapshot_applied = False

        async def connect(self) -> None:
            return None

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            return None

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            if not self._snapshot_applied:
                self._snapshot_applied = True
                self._store.apply_snapshot(
                    {
                        "ticker": "KXMATCH-TEST",
                        "seq": 1,
                        "yes": [{"price": 55, "size": 100}],
                        "no": [{"price": 52, "size": 80}],
                    }
                )
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            return None

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return [
            {
                "ticker": "KXMATCH-TEST",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "Test Market",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            }
        ]

    config_path = tmp_path / "test-config.yaml"
    db_path = tmp_path / "bot.db"
    config_path.write_text(
        "\n".join(
            [
                "paper:",
                "  fill_model: touch_cross",
                "strategies:",
                "  arbitrage: true",
                "  probability: false",
                "execution:",
                "  default_order_mode: maker",
                "subscription:",
                "  tier1_max_tickers: 50",
                "  tier1_hours_before_kickoff: 24",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
                "  snapshot_flush_sec: 0.05",
                "  top_of_book_log_sec: 0.05",
                "market_graph:",
                "  refresh_sec: 3600",
            ]
        ),
        encoding="utf-8",
    )

    def _load_graph(_markets: list[dict[str, object]], overrides_path: Path | None = None) -> MarketGraph:
        return MarketGraph(partition_sets=[], implication_edges=[])

    with caplog.at_level("INFO"):
        await run(
            config_path=config_path,
            settings=_settings(),
            ws_client_factory=lambda s, store: _FakeWsClient(s, store),
            rest_list_markets=_mock_rest,
            load_market_graph_fn=_load_graph,
            run_duration_sec=0.6,
            now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        )

    assert any("arb_executed" in record.message and "status=complete" in record.message for record in caplog.records)
    assert any("basket_fill_ratio" in record.message for record in caplog.records)

    conn = await aiosqlite.connect(db_path)
    try:
        cursor = await conn.execute(
            "SELECT action, reason_json FROM decisions WHERE action = 'fill_metric' ORDER BY id DESC LIMIT 1"
        )
        row = await cursor.fetchone()
    finally:
        await conn.close()

    assert row is not None
    action, reason_json = row
    assert action == "fill_metric"
    reason = json.loads(reason_json)
    assert reason["fill_ratio"] == pytest.approx(1.0)
    assert reason["filled_legs"] == 2
