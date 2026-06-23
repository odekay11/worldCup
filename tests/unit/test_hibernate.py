from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from soccer_bot.config import Settings
from soccer_bot.execution.paper_broker import PaperBroker
from soccer_bot.main import (
    DEFAULT_KILL_SWITCH_PATH,
    HibernateConfig,
    apply_kill_switch_trigger_file,
    is_hibernate_active,
    open_position_tickers,
    resolve_hibernate_config,
    run,
    _recv_loop,
)


def _settings() -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
        api_football_key="football-key",
    )


def test_resolve_hibernate_config_defaults() -> None:
    config = resolve_hibernate_config({})
    assert config.enabled is False
    assert config.auto_after == "2026-07-20"


def test_resolve_hibernate_config_overrides() -> None:
    config = resolve_hibernate_config(
        {"hibernate": {"enabled": True, "auto_after": "2026-08-01"}}
    )
    assert config.enabled is True
    assert config.auto_after == "2026-08-01"


def test_is_hibernate_active_when_enabled() -> None:
    config = HibernateConfig(enabled=True, auto_after="2099-01-01")
    now = datetime(2026, 6, 1, tzinfo=UTC)
    assert is_hibernate_active(config, now=now) is True


def test_is_hibernate_active_when_auto_after_passed() -> None:
    config = HibernateConfig(enabled=False, auto_after="2026-07-20")
    now = datetime(2026, 7, 20, 0, 0, 0, tzinfo=UTC)
    assert is_hibernate_active(config, now=now) is True
    assert is_hibernate_active(config, now=datetime(2026, 7, 21, tzinfo=UTC)) is True


def test_is_hibernate_inactive_before_auto_after() -> None:
    config = HibernateConfig(enabled=False, auto_after="2026-07-20")
    now = datetime(2026, 7, 19, tzinfo=UTC)
    assert is_hibernate_active(config, now=now) is False


def test_open_position_tickers_from_broker() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    broker.on_book_update("POS-A", yes_ask=44, yes_size_at_price=100)
    broker.on_book_update("POS-B", yes_ask=50)
    asyncio.run(broker.place_limit("POS-A", side="yes", price_cents=45, qty=10))
    assert open_position_tickers(broker) == {"POS-A"}


def test_apply_kill_switch_trigger_file_triggers_when_exists(tmp_path: Path) -> None:
    from soccer_bot.risk.kill_switch import KillSwitch, KillSwitchConfig

    trigger_path = tmp_path / "kill_switch.trigger"
    trigger_path.write_text("2026-06-23T12:00:00+00:00", encoding="utf-8")
    kill_switch = KillSwitch(KillSwitchConfig())

    reason = apply_kill_switch_trigger_file(kill_switch, trigger_path)

    assert reason == "2026-06-23T12:00:00+00:00"
    assert kill_switch.is_triggered is True
    assert kill_switch.trigger_reason == "2026-06-23T12:00:00+00:00"


def test_apply_kill_switch_trigger_file_noop_when_missing(tmp_path: Path) -> None:
    from soccer_bot.risk.kill_switch import KillSwitch, KillSwitchConfig

    kill_switch = KillSwitch(KillSwitchConfig())
    reason = apply_kill_switch_trigger_file(kill_switch, tmp_path / "missing.trigger")

    assert reason is None
    assert kill_switch.is_triggered is False


@pytest.mark.asyncio
async def test_recv_loop_records_feed_success_and_checks_disconnect() -> None:
    from datetime import timedelta

    from soccer_bot.alerts import AlertConfig, AlertService
    from soccer_bot.market_data.orderbook import OrderBookStore

    now = datetime(2026, 6, 23, 12, 0, 0, tzinfo=UTC)
    alert_service = AlertService(
        config=AlertConfig(enabled=True, feed_disconnect_sec=300),
        _env={"ALERT_WEBHOOK_URL": "https://example.logic.azure.com/webhook"},
    )
    alert_service.record_feed_success(at=now - timedelta(seconds=301))
    alert_service.check_feed_disconnect = AsyncMock(return_value=True)  # type: ignore[method-assign]
    alert_service.record_feed_success = MagicMock(wraps=alert_service.record_feed_success)  # type: ignore[method-assign]

    stop_event = asyncio.Event()
    store = OrderBookStore()

    class _WsClient:
        calls = 0

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            _WsClient.calls += 1
            if _WsClient.calls == 1:
                return {"type": "ok"}
            stop_event.set()
            raise asyncio.TimeoutError()

    task = asyncio.create_task(
        _recv_loop(
            _WsClient(),
            stop_event,
            store=store,
            alert_service=alert_service,
        )
    )
    await asyncio.wait_for(task, timeout=1.0)

    alert_service.record_feed_success.assert_called()
    alert_service.check_feed_disconnect.assert_awaited()


@pytest.mark.asyncio
async def test_run_skips_strategies_in_hibernate(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    class _FakeWsClient:
        def __init__(self, _settings: Settings, _store: object) -> None:
            self.subscribed: list[str] = []

        async def connect(self) -> None:
            return None

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            self.subscribed = list(tickers)

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            return None

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return [
            {
                "ticker": "KXMATCH-NEW",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "New market",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            },
            {
                "ticker": "KXMATCH-POS-H",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "Position market",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            },
        ]

    config_path = tmp_path / "hibernate-config.yaml"
    db_path = tmp_path / "bot.db"
    config_path.write_text(
        "\n".join(
            [
                "hibernate:",
                "  enabled: true",
                "strategies:",
                "  arbitrage: true",
                "  probability: false",
                "paper:",
                "  fill_model: queue_aware",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
                "settlement:",
                "  enabled: false",
            ]
        ),
        encoding="utf-8",
    )

    holder: dict[str, _FakeWsClient] = {}
    arb_ran = {"value": False}

    original_arb = __import__("soccer_bot.main", fromlist=["_arbitrage_scan_loop"])._arbitrage_scan_loop

    async def _spy_arb(**kwargs: object) -> None:
        arb_ran["value"] = True
        await original_arb(**kwargs)

    caplog.set_level(logging.INFO)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("soccer_bot.main._arbitrage_scan_loop", _spy_arb)
        client = _FakeWsClient(_settings(), object())
        holder["client"] = client

        def _ws_factory(settings: Settings, store: object) -> _FakeWsClient:
            c = _FakeWsClient(settings, store)
            holder["client"] = c
            return c

        result = await run(
            config_path=config_path,
            settings=_settings(),
            ws_client_factory=_ws_factory,
            rest_list_markets=_mock_rest,
            run_duration_sec=0.05,
            now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        )

    assert result == 0
    assert arb_ran["value"] is False
    assert holder["client"].subscribed == []
    assert any("hibernate_entered" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_run_subscribes_position_tickers_in_hibernate(tmp_path: Path) -> None:
    class _FakeWsClient:
        def __init__(self, _settings: Settings, _store: object) -> None:
            self.subscribed: list[str] = []

        async def connect(self) -> None:
            return None

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            self.subscribed = list(tickers)

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            return None

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return [
            {
                "ticker": "KXMATCH-NEW",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "New market",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            },
            {
                "ticker": "KXMATCH-POS-H",
                "event_ticker": "KXMATCH",
                "status": "open",
                "title": "Position market",
                "kickoff_at": "2026-06-22T12:00:00+00:00",
            },
        ]

    config_path = tmp_path / "hibernate-config.yaml"
    db_path = tmp_path / "bot.db"
    config_path.write_text(
        "\n".join(
            [
                "hibernate:",
                "  enabled: true",
                "strategies:",
                "  arbitrage: true",
                "paper:",
                "  fill_model: queue_aware",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
                "settlement:",
                "  enabled: false",
            ]
        ),
        encoding="utf-8",
    )

    holder: dict[str, _FakeWsClient] = {}

    def _ws_factory(settings: Settings, store: object) -> _FakeWsClient:
        client = _FakeWsClient(settings, store)
        holder["client"] = client
        return client

    broker = PaperBroker(fill_model="touch_cross")
    broker.on_book_update("KXMATCH-POS-H", yes_ask=44, yes_size_at_price=100)
    await broker.place_limit("KXMATCH-POS-H", side="yes", price_cents=45, qty=5)

    original_wire = __import__("soccer_bot.main", fromlist=["_wire_execution_engine"])._wire_execution_engine

    def _wire_with_broker(settings: Settings, config: object, store: object, **kwargs: object) -> object:
        from soccer_bot.main import ExecutionComponents

        components = original_wire(settings, config, store)  # type: ignore[arg-type]
        return ExecutionComponents(
            engine=components.engine,
            broker=broker,
            basket_executor=components.basket_executor,
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("soccer_bot.main._wire_execution_engine", _wire_with_broker)
        await run(
            config_path=config_path,
            settings=_settings(),
            ws_client_factory=_ws_factory,
            rest_list_markets=_mock_rest,
            run_duration_sec=0.05,
            now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        )

    assert holder["client"].subscribed == ["KXMATCH-POS-H"]


@pytest.mark.asyncio
async def test_run_keeps_settlement_in_hibernate(tmp_path: Path) -> None:
    settlement_ran = asyncio.Event()

    class _FakeWsClient:
        async def connect(self) -> None:
            return None

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            return None

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            return None

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return []

    async def _spy_settlement(**kwargs: object) -> None:
        settlement_ran.set()
        stop_event = kwargs["stop_event"]
        while not stop_event.is_set():  # type: ignore[index]
            await asyncio.sleep(0.01)

    config_path = tmp_path / "hibernate-config.yaml"
    db_path = tmp_path / "bot.db"
    config_path.write_text(
        "\n".join(
            [
                "hibernate:",
                "  enabled: true",
                "paper:",
                "  fill_model: queue_aware",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
                "settlement:",
                "  enabled: true",
            ]
        ),
        encoding="utf-8",
    )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("soccer_bot.main._settlement_loop", _spy_settlement)
        await run(
            config_path=config_path,
            settings=_settings(),
            ws_client_factory=lambda s, st: _FakeWsClient(),
            rest_list_markets=_mock_rest,
            run_duration_sec=0.05,
            now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        )

    assert settlement_ran.is_set()


@pytest.mark.asyncio
async def test_run_applies_kill_switch_from_trigger_file(tmp_path: Path) -> None:
    from soccer_bot.risk.kill_switch import KillSwitch

    class _FakeWsClient:
        async def connect(self) -> None:
            return None

        async def subscribe_orderbook(self, tickers: list[str]) -> None:
            return None

        async def recv_one(self, timeout: float = 10.0) -> dict[str, object]:
            await asyncio.sleep(0)
            raise asyncio.TimeoutError()

        async def close(self) -> None:
            return None

    async def _mock_rest(_settings: Settings) -> list[dict[str, object]]:
        return []

    config_path = tmp_path / "config.yaml"
    db_path = tmp_path / "bot.db"
    kill_switch_path = tmp_path / "kill_switch.trigger"
    kill_switch_path.write_text("operator halt", encoding="utf-8")

    config_path.write_text(
        "\n".join(
            [
                "paper:",
                "  fill_model: queue_aware",
                "persistence:",
                f"  db_path: {db_path.as_posix()}",
                "settlement:",
                "  enabled: false",
            ]
        ),
        encoding="utf-8",
    )

    captured: dict[str, KillSwitch] = {}

    original_recv = __import__("soccer_bot.main", fromlist=["_recv_loop"])._recv_loop

    async def _recv_capture(ws_client: object, stop_event: object, **kwargs: object) -> None:
        ks = kwargs.get("kill_switch")
        if isinstance(ks, KillSwitch):
            captured["ks"] = ks
        await original_recv(ws_client, stop_event, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("soccer_bot.main._recv_loop", _recv_capture)
        await run(
            config_path=config_path,
            settings=_settings(),
            ws_client_factory=lambda s, st: _FakeWsClient(),
            rest_list_markets=_mock_rest,
            run_duration_sec=0.08,
            kill_switch_path=kill_switch_path,
            now_provider=lambda: datetime(2026, 6, 22, 10, 0, 0, tzinfo=UTC),
        )

    assert captured["ks"].is_triggered is True
    assert captured["ks"].trigger_reason == "operator halt"


def test_default_kill_switch_path() -> None:
    assert DEFAULT_KILL_SWITCH_PATH == Path("data/kill_switch.trigger")
