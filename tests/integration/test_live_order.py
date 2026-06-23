from __future__ import annotations

import os

import pytest

from soccer_bot.execution.live_broker import LiveBroker


@pytest.mark.integration
async def test_place_and_cancel_far_from_market(settings) -> None:
    market_ticker = os.getenv("KALSHI_TEST_MARKET_TICKER", "").strip()
    if not market_ticker:
        pytest.skip("Set KALSHI_TEST_MARKET_TICKER to run live order integration test")

    async with LiveBroker(settings) as broker:
        order = await broker.place_limit(
            market_ticker,
            side="yes",
            price_cents=1,
            qty=1,
        )

    assert order.client_order_id
    assert order.order_id
    assert order.status in {"open", "filled"}

    if order.status == "open":
        async with LiveBroker(settings) as broker:
            await broker.cancel_order(order)
        assert order.status == "cancelled"
