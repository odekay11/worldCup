import pytest

from soccer_bot.execution.paper_broker import PaperBroker


@pytest.mark.asyncio
async def test_queue_aware_fills_less_often_than_touch_cross() -> None:
    touch = PaperBroker(fill_model="touch_cross")
    queue = PaperBroker(fill_model="queue_aware")

    touch_fills = 0
    queue_fills = 0
    for idx in range(20):
        ticker = f"TICK-{idx}"
        touch_order = await touch.place_limit(ticker, side="yes", price_cents=45, qty=10)
        queue_order = await queue.place_limit(ticker, side="yes", price_cents=45, qty=10)

        # Large queue in front of us: deterministic queue-aware model should not fill.
        touch.on_book_update(ticker, yes_ask=45, yes_size_at_price=1_000)
        queue.on_book_update(ticker, yes_ask=45, yes_size_at_price=1_000)

        touch_fills += int(touch_order.status == "filled")
        queue_fills += int(queue_order.status == "filled")

    assert queue_fills < touch_fills
    assert touch_fills == 20
    assert queue_fills == 0
