from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kalshi.errors import KalshiRateLimitError

from soccer_bot.config import Settings
from soccer_bot.execution.live_broker import (
    LiveBroker,
    LiveNotionalCapExceeded,
    order_notional_usd,
)


def _settings(*, max_live_notional_usd: float = 200.0) -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
        trading_mode="live",
        max_live_notional_usd=max_live_notional_usd,
    )


def _api_order(
    *,
    client_order_id: str,
    ticker: str = "KXMATCH-TEST",
    side: str = "yes",
    status: str = "resting",
    order_id: str = "order-1",
) -> SimpleNamespace:
    return SimpleNamespace(
        client_order_id=client_order_id,
        ticker=ticker,
        side=side,
        status=status,
        order_id=order_id,
    )


def _mock_client(*, create_side_effect=None) -> SimpleNamespace:
    orders = SimpleNamespace(
        create=AsyncMock(side_effect=create_side_effect),
        cancel=AsyncMock(),
        list=AsyncMock(),
    )
    return SimpleNamespace(orders=orders)


@pytest.mark.asyncio
async def test_rejects_single_order_above_notional_cap() -> None:
    broker = LiveBroker(_settings(max_live_notional_usd=200.0), client=_mock_client())

    with pytest.raises(LiveNotionalCapExceeded, match="live notional cap exceeded"):
        await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=50, qty=500)


@pytest.mark.asyncio
async def test_rejects_cumulative_notional_above_cap() -> None:
    client = _mock_client()

    async def _create(**kwargs: object) -> SimpleNamespace:
        return _api_order(client_order_id=str(kwargs["client_order_id"]))

    client.orders.create.side_effect = _create
    broker = LiveBroker(_settings(max_live_notional_usd=200.0), client=client)

    first = await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=50, qty=300)
    assert first.status == "open"
    assert broker.deployed_notional_usd == pytest.approx(150.0)

    with pytest.raises(LiveNotionalCapExceeded):
        await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=50, qty=200)


@pytest.mark.asyncio
async def test_allows_order_within_notional_cap() -> None:
    client = _mock_client()

    async def _create(**kwargs: object) -> SimpleNamespace:
        return _api_order(client_order_id=str(kwargs["client_order_id"]))

    client.orders.create.side_effect = _create
    broker = LiveBroker(_settings(max_live_notional_usd=200.0), client=client)

    order = await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=40, qty=10)

    assert order.status == "open"
    assert order.price_cents == 40
    assert order.qty == 10
    assert broker.deployed_notional_usd == pytest.approx(order_notional_usd(40, 10))


@pytest.mark.asyncio
async def test_uses_uuid_client_order_id() -> None:
    captured: dict[str, object] = {}
    client = _mock_client()

    async def _create(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _api_order(client_order_id=str(kwargs["client_order_id"]))

    client.orders.create.side_effect = _create
    broker = LiveBroker(_settings(), client=client)

    order = await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=45, qty=1)

    assert order.client_order_id == captured["client_order_id"]
    uuid.UUID(order.client_order_id)


@pytest.mark.asyncio
async def test_retries_on_rate_limit_with_backoff() -> None:
    calls = 0
    client = _mock_client()

    async def _create(**kwargs: object) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise KalshiRateLimitError("rate limited", status_code=429, retry_after=0.01)
        return _api_order(client_order_id=str(kwargs["client_order_id"]))

    client.orders.create.side_effect = _create
    broker = LiveBroker(
        _settings(),
        client=client,
        backoff_base_sec=0.01,
        backoff_max_sec=0.05,
    )

    order = await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=45, qty=1)

    assert calls == 3
    assert order.status == "open"


@pytest.mark.asyncio
async def test_cancel_releases_reserved_notional() -> None:
    client = _mock_client()

    async def _create(**kwargs: object) -> SimpleNamespace:
        return _api_order(client_order_id=str(kwargs["client_order_id"]))

    client.orders.create.side_effect = _create
    broker = LiveBroker(_settings(max_live_notional_usd=200.0), client=client)

    order = await broker.place_limit("KXMATCH-TEST", side="yes", price_cents=50, qty=10)
    assert broker.deployed_notional_usd == pytest.approx(5.0)

    await broker.cancel_order(order)

    assert order.status == "cancelled"
    assert broker.deployed_notional_usd == pytest.approx(0.0)
    client.orders.cancel.assert_awaited_once_with("order-1")
