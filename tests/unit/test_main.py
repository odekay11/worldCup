from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from soccer_bot.config import Settings
from soccer_bot.main import MainConfig, discover_tier1_tickers, resolve_main_config, run


def _settings() -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
    )


@pytest.mark.asyncio
async def test_discover_tier1_tickers_from_mock_markets() -> None:
    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return [
            {
                "ticker": "KXMATCH-SOON",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "Soon",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            },
            {
                "ticker": "KXMATCH-LATER",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "Later",
                "kickoff_at": "2026-06-24T12:00:00+00:00",
            },
            {
                "ticker": "KXNBA-NONSOCCER",
                "event_ticker": "KXNBA",
                "status": "open",
                "title": "Not soccer",
            },
        ]

    config = MainConfig(tier1_max_tickers=10, tier1_hours_before_kickoff=24)
    tier1 = await discover_tier1_tickers(
        _settings(),
        config,
        rest_list_markets=_mock_rest,
        now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
    )
    assert tier1 == ["KXMATCH-SOON"]


def test_resolve_main_config_reads_snapshot_flush_sec() -> None:
    config = resolve_main_config(
        {
            "persistence": {
                "db_path": "data/custom.db",
                "snapshot_flush_sec": 0.25,
            }
        }
    )
    assert config.db_path == Path("data/custom.db")
    assert config.snapshot_flush_sec == 0.25


def test_resolve_main_config_reads_probability_statsbomb_path() -> None:
    config = resolve_main_config(
        {
            "probability": {
                "statsbomb_path": "data/custom_statsbomb.json",
            }
        }
    )
    assert config.probability.statsbomb_path == Path("data/custom_statsbomb.json")


@pytest.mark.asyncio
async def test_run_assembles_main_components_without_live_network(tmp_path: Path) -> None:
    class _FakeWsClient:
        def __init__(self, _settings: Settings, _store: object) -> None:
            self.connected = False
            self.closed = False
            self.subscribed: list[str] = []

        async def connect(self) -> None:
            self.connected = True

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            self.subscribed = list(tickers)

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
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
    config_path.write_text(
        "\n".join(
            [
                "paper:",
                "  fill_model: queue_aware",
                "subscription:",
                "  tier1_max_tickers: 50",
                "  tier1_hours_before_kickoff: 24",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
            ]
        ),
        encoding="utf-8",
    )

    holder: dict[str, _FakeWsClient] = {}

    def _ws_factory(settings: Settings, store: object) -> _FakeWsClient:
        client = _FakeWsClient(settings, store)
        holder["client"] = client
        return client

    result = await run(
        config_path=config_path,
        settings=_settings(),
        ws_client_factory=_ws_factory,
        rest_list_markets=_mock_rest,
        run_duration_sec=0.02,
        now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
    )

    client = holder["client"]
    assert result == 0
    assert client.connected is True
    assert client.closed is True
    assert client.subscribed == ["KXMATCH-TEST"]
    assert db_path.exists()
