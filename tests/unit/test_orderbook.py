import json
from pathlib import Path

from soccer_bot.market_data.orderbook import OrderBookStore


def test_apply_snapshot_then_delta() -> None:
    fixture_path = Path(__file__).resolve().parents[1] / "fixtures" / "orderbook_snapshot.json"
    raw = json.loads(fixture_path.read_text(encoding="utf-8"))

    store = OrderBookStore()
    store.apply_snapshot(raw["snapshot"])
    store.apply_delta(raw["delta"])

    book = store.get(raw["snapshot"]["ticker"])
    assert book.yes_bids[0].price_cents == raw["expected_best_yes_bid"]
    assert book.seq == raw["expected_seq"]
