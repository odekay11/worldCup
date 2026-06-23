import asyncio
import os

import pytest

from soccer_bot.adapters.kalshi_ws import KalshiWsClient
from soccer_bot.config import Settings


@pytest.mark.integration
async def test_connect_and_receive_snapshot(settings: Settings):
    market_ticker = os.getenv("KALSHI_TEST_MARKET_TICKER", "").strip()
    if not market_ticker:
        pytest.skip("Set KALSHI_TEST_MARKET_TICKER to run live WS integration test")

    client = KalshiWsClient(settings)
    await client.connect()
    await client.subscribe_orderbook([market_ticker])

    msg = None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 20.0

    try:
        while loop.time() < deadline:
            remaining = max(0.1, deadline - loop.time())
            candidate = await client.recv_one(timeout=min(5.0, remaining))
            if candidate.get("type") in {"orderbook_snapshot", "orderbook_delta"}:
                msg = candidate
                break
    finally:
        await client.close()

    if msg is None:
        pytest.fail("Timed out waiting for orderbook_snapshot/orderbook_delta message")
    assert msg["type"] in {"orderbook_snapshot", "orderbook_delta"}
