import json

import pytest

from soccer_bot.adapters.kalshi_ws import KalshiWsClient
from soccer_bot.config import Settings
from soccer_bot.market_data.orderbook import OrderBookStore


class _FakeWebSocket:
    def __init__(self, incoming: list[str] | None = None) -> None:
        self._incoming = list(incoming or [])
        self.sent: list[str] = []
        self.closed = False

    async def recv(self) -> str:
        if not self._incoming:
            raise RuntimeError("No incoming websocket messages available")
        return self._incoming.pop(0)

    async def send(self, payload: str) -> None:
        self.sent.append(payload)

    async def close(self) -> None:
        self.closed = True


def _settings() -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
    )


@pytest.mark.asyncio
async def test_subscribe_uses_incrementing_int_ids_and_orderbook_delta_channel() -> None:
    client = KalshiWsClient(_settings())
    fake_ws = _FakeWebSocket()
    client._ws = fake_ws

    await client.subscribe_orderbook(["KXMARKET-TEST"])

    sent_payload = json.loads(fake_ws.sent[0])
    assert sent_payload["id"] == 1
    assert isinstance(sent_payload["id"], int)
    assert sent_payload["cmd"] == "subscribe"
    assert sent_payload["params"]["channels"] == ["orderbook_delta"]


@pytest.mark.asyncio
async def test_recv_normalizes_envelope_and_applies_snapshot_then_delta_to_store() -> None:
    messages = [
        json.dumps({"type": "subscribed", "msg": {"sid": 77}}),
        json.dumps(
            {
                "type": "orderbook_snapshot",
                "sid": 77,
                "seq": 100,
                "msg": {
                    "market_ticker": "KXMARKET-TEST",
                    "yes_dollars_fp": [["0.47", "10.00"]],
                    "no_dollars_fp": [["0.53", "6.00"]],
                },
            }
        ),
        json.dumps(
            {
                "type": "orderbook_delta",
                "sid": 77,
                "seq": 101,
                "msg": {
                    "market_ticker": "KXMARKET-TEST",
                    "side": "yes",
                    "price_dollars": "0.47",
                    "delta_fp": "-2.00",
                },
            }
        ),
    ]
    store = OrderBookStore()
    client = KalshiWsClient(_settings(), store=store)
    client._ws = _FakeWebSocket(messages)

    subscribed = await client.recv_one(timeout=1)
    snapshot = await client.recv_one(timeout=1)
    delta = await client.recv_one(timeout=1)

    assert subscribed["type"] == "subscribed"
    assert snapshot["type"] == "orderbook_snapshot"
    assert snapshot["sid"] == 77
    assert snapshot["seq"] == 100
    assert delta["type"] == "orderbook_delta"
    assert delta["sid"] == 77
    assert delta["seq"] == 101
    assert client._subscription_sid == 77

    book = store.get("KXMARKET-TEST")
    assert book.seq == 101
    assert book.yes_bids[0].price_cents == 47
    assert book.yes_bids[0].size == 8


@pytest.mark.asyncio
async def test_recv_applies_deltas_across_multiple_markets_on_shared_sid_seq() -> None:
    """Kalshi increments seq once per subscription, not per market ticker."""
    messages = [
        json.dumps({"type": "subscribed", "msg": {"sid": 77}}),
        json.dumps(
            {
                "type": "orderbook_snapshot",
                "sid": 77,
                "seq": 1,
                "msg": {
                    "market_ticker": "KXWCGAME-A",
                    "yes_dollars_fp": [["0.66", "10.00"]],
                    "no_dollars_fp": [["0.31", "6.00"]],
                },
            }
        ),
        json.dumps(
            {
                "type": "orderbook_snapshot",
                "sid": 77,
                "seq": 2,
                "msg": {
                    "market_ticker": "KXWCGAME-B",
                    "yes_dollars_fp": [["0.16", "10.00"]],
                    "no_dollars_fp": [["0.84", "6.00"]],
                },
            }
        ),
        json.dumps(
            {
                "type": "orderbook_delta",
                "sid": 77,
                "seq": 3,
                "msg": {
                    "market_ticker": "KXWCGAME-A",
                    "side": "yes",
                    "price_dollars": "0.66",
                    "delta_fp": "2.00",
                },
            }
        ),
        json.dumps(
            {
                "type": "orderbook_delta",
                "sid": 77,
                "seq": 4,
                "msg": {
                    "market_ticker": "KXWCGAME-B",
                    "side": "yes",
                    "price_dollars": "0.16",
                    "delta_fp": "1.00",
                },
            }
        ),
    ]
    store = OrderBookStore()
    client = KalshiWsClient(_settings(), store=store)
    client._ws = _FakeWebSocket(messages)

    await client.recv_one(timeout=1)
    await client.recv_one(timeout=1)
    await client.recv_one(timeout=1)
    await client.recv_one(timeout=1)
    await client.recv_one(timeout=1)

    book_a = store.get("KXWCGAME-A")
    book_b = store.get("KXWCGAME-B")
    assert book_a.seq == 3
    assert book_a.yes_bids[0].size == 12
    assert book_b.seq == 4
    assert book_b.yes_bids[0].size == 11
