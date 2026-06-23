from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from soccer_bot.config import Settings
from soccer_bot.main import MainConfig, MarketGraphHolder, resolve_main_config, run
from soccer_bot.market_graph.models import MarketGraph, PartitionSet


def _settings() -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
    )


def _soccer_markets() -> list[dict[str, object]]:
    return [
        {
            "ticker": "KXMATCH-USA-ENG-H",
            "event_ticker": "KXMATCH-USA-ENG-26",
            "status": "open",
            "title": "USA win",
            "kickoff_at": "2026-06-22T12:00:00+00:00",
        },
        {
            "ticker": "KXMATCH-USA-ENG-D",
            "event_ticker": "KXMATCH-USA-ENG-26",
            "status": "open",
            "title": "Draw",
            "kickoff_at": "2026-06-22T12:00:00+00:00",
        },
        {
            "ticker": "KXMATCH-USA-ENG-A",
            "event_ticker": "KXMATCH-USA-ENG-26",
            "status": "open",
            "title": "England win",
            "kickoff_at": "2026-06-22T12:00:00+00:00",
        },
    ]


class _FakeWsClient:
    def __init__(self, _settings: Settings, _store: object) -> None:
        self.connected = False
        self.closed = False

    async def connect(self) -> None:
        self.connected = True

    async def subscribe_orderbook(self, tickers: list[str]) -> None:
        return None

    async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
        await asyncio.sleep(0)
        raise asyncio.TimeoutError()

    async def close(self) -> None:
        self.closed = True


def _write_main_config(
    path: Path,
    *,
    db_path: Path,
    market_graph_refresh_sec: float | None = None,
) -> None:
    lines = [
        "paper:",
        "  fill_model: queue_aware",
        "subscription:",
        "  tier1_max_tickers: 50",
        "  tier1_hours_before_kickoff: 24",
        "persistence:",
        f"  db_path: {db_path.as_posix()}",
    ]
    if market_graph_refresh_sec is not None:
        lines.extend(
            [
                "market_graph:",
                f"  refresh_sec: {market_graph_refresh_sec}",
            ]
        )
    path.write_text("\n".join(lines), encoding="utf-8")


def test_resolve_main_config_reads_market_graph_refresh_sec() -> None:
    config = resolve_main_config(
        {
            "market_graph": {
                "refresh_sec": 1800,
                "overrides_path": "config/custom_graph.yaml",
            }
        }
    )
    assert config.market_graph_refresh_sec == 1800.0
    assert config.market_graph_overrides_path == Path("config/custom_graph.yaml")


@pytest.mark.asyncio
async def test_market_graph_loaded_on_startup(tmp_path: Path) -> None:
    refresh_calls: list[tuple[list[dict[str, Any]], Path | None]] = []

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return _soccer_markets()

    def _mock_load(
        markets: list[dict[str, Any]],
        overrides_path: Path | None = None,
    ) -> MarketGraph:
        refresh_calls.append((list(markets), overrides_path))
        return MarketGraph(
            partition_sets=[
                PartitionSet(
                    id="test-partition",
                    contract_type="match_1x2",
                    tickers=["KXMATCH-USA-ENG-H", "KXMATCH-USA-ENG-D", "KXMATCH-USA-ENG-A"],
                )
            ],
            implication_edges=[],
        )

    config_path = tmp_path / "test-config.yaml"
    db_path = tmp_path / "bot.db"
    overrides_path = tmp_path / "market_graph.yaml"
    overrides_path.write_text("partition_sets: []\nimplication_edges: []\n", encoding="utf-8")
    _write_main_config(config_path, db_path=db_path, market_graph_refresh_sec=3600)

    holder = MarketGraphHolder()

    await run(
        config_path=config_path,
        settings=_settings(),
        ws_client_factory=lambda s, store: _FakeWsClient(s, store),
        rest_list_markets=_mock_rest,
        run_duration_sec=0.02,
        now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        market_graph_holder=holder,
        load_market_graph_fn=_mock_load,
        market_graph_overrides_path=overrides_path,
    )

    assert len(refresh_calls) >= 1
    assert len(refresh_calls[0][0]) == 3
    assert refresh_calls[0][1] == overrides_path
    assert holder.graph is not None
    assert holder.graph.partition_sets[0].id == "test-partition"


@pytest.mark.asyncio
async def test_market_graph_refreshes_periodically(tmp_path: Path) -> None:
    refresh_count = 0

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return _soccer_markets()

    def _mock_load(
        markets: list[dict[str, Any]],
        overrides_path: Path | None = None,
    ) -> MarketGraph:
        nonlocal refresh_count
        refresh_count += 1
        return MarketGraph(partition_sets=[], implication_edges=[])

    config_path = tmp_path / "test-config.yaml"
    db_path = tmp_path / "bot.db"
    _write_main_config(config_path, db_path=db_path, market_graph_refresh_sec=0.03)

    await run(
        config_path=config_path,
        settings=_settings(),
        ws_client_factory=lambda s, store: _FakeWsClient(s, store),
        rest_list_markets=_mock_rest,
        run_duration_sec=0.1,
        now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        load_market_graph_fn=_mock_load,
    )

    assert refresh_count >= 2
