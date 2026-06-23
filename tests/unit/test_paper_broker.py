import pytest

from soccer_bot.execution.paper_broker import PaperBroker


@pytest.mark.asyncio
async def test_paper_maker_fill_when_ask_crosses() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    order = await broker.place_limit("TICK", side="yes", price_cents=45, qty=10)

    broker.on_book_update("TICK", yes_ask=44)

    assert order.status == "filled"
    assert broker.position("TICK").qty == 10


@pytest.mark.asyncio
async def test_touch_alias_maps_to_touch_cross() -> None:
    broker = PaperBroker(fill_model="touch")
    order = await broker.place_limit("TICK", side="yes", price_cents=45, qty=5)

    broker.on_book_update("TICK", yes_ask=45)

    assert order.status == "filled"
