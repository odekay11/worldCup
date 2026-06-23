"""Task 13: multi-leg basket execution and partial-fill unwind."""

from __future__ import annotations

import asyncio
from typing import Callable

import pytest

from soccer_bot.config import Settings
from soccer_bot.execution.basket import BasketExecutor, BasketLeg
from soccer_bot.execution.engine import ExecutionEngine
from soccer_bot.execution.paper_broker import PaperBroker


def _settings(*, trading_mode: str = "paper") -> Settings:
    return Settings.model_construct(
        kalshi_api_key_id="test-key-id",
        kalshi_private_key_path="test-private-key.pem",
        kalshi_env="demo",
        trading_mode=trading_mode,
    )


def _legs() -> list[BasketLeg]:
    return [
        BasketLeg(ticker="LEG-A", side="yes", price_cents=45, qty=10),
        BasketLeg(ticker="LEG-B", side="yes", price_cents=45, qty=10),
        BasketLeg(ticker="LEG-C", side="yes", price_cents=45, qty=10),
    ]


@pytest.mark.asyncio
async def test_basket_places_all_legs_with_shared_basket_id() -> None:
    broker = PaperBroker(fill_model="touch_cross")
    engine = ExecutionEngine(_settings(), broker)
    executor = BasketExecutor(
        engine,
        broker,
        partial_timeout_sec=0.01,
        slippage_cap_cents=5,
    )

    result = await executor.execute(_legs())

    basket_ids = {leg.order.basket_id for leg in result.legs}
    assert len(basket_ids) == 1
    assert result.basket_id in basket_ids
    assert len(result.legs) == 3


@pytest.mark.asyncio
async def test_full_basket_completes_without_unwind() -> None:
    broker = PaperBroker(fill_model="queue_aware")
    engine = ExecutionEngine(_settings(), broker)
    executor = BasketExecutor(engine, broker, partial_timeout_sec=0.2, slippage_cap_cents=5)

    task = asyncio.create_task(executor.execute(_legs()))

    await asyncio.sleep(0)
    for ticker in ("LEG-A", "LEG-B", "LEG-C"):
        broker.on_book_update(ticker, yes_ask=44, yes_size_at_price=5)

    result = await task

    assert result.status == "complete"
    assert result.unwind_result is None
    assert broker.position("LEG-A").qty == 10
    assert broker.position("LEG-B").qty == 10
    assert broker.position("LEG-C").qty == 10


@pytest.mark.asyncio
async def test_partial_fill_timeout_unwinds_filled_legs_queue_aware() -> None:
    broker = PaperBroker(fill_model="queue_aware")
    engine = ExecutionEngine(_settings(), broker)
    alerts: list[str] = []
    executor = BasketExecutor(
        engine,
        broker,
        partial_timeout_sec=0.1,
        slippage_cap_cents=5,
        on_alert=alerts.append,
    )

    task = asyncio.create_task(executor.execute(_legs()))

    await asyncio.sleep(0)
    broker.on_book_update("LEG-A", yes_ask=44, yes_size_at_price=5, no_ask=56, no_size_at_price=100)
    broker.on_book_update("LEG-B", yes_ask=44, yes_size_at_price=5, no_ask=56, no_size_at_price=100)
    broker.on_book_update("LEG-C", yes_ask=44, yes_size_at_price=1_000)

    result = await task

    assert result.status == "unwound"
    assert result.unwind_result is not None
    assert result.unwind_result.action == "unwound"
    assert set(result.unwind_result.legs_unwound) == {"LEG-A", "LEG-B"}
    assert broker.position("LEG-A").qty == 0
    assert broker.position("LEG-B").qty == 0
    assert broker.position("LEG-C").qty == 0
    assert not alerts


@pytest.mark.asyncio
async def test_unwind_holds_and_alerts_when_slippage_exceeded() -> None:
    broker = PaperBroker(fill_model="queue_aware")
    engine = ExecutionEngine(_settings(), broker)
    alerts: list[str] = []
    executor = BasketExecutor(
        engine,
        broker,
        partial_timeout_sec=0.1,
        slippage_cap_cents=5,
        on_alert=alerts.append,
    )

    legs = [
        BasketLeg(ticker="LEG-A", side="yes", price_cents=45, qty=10),
        BasketLeg(ticker="LEG-B", side="yes", price_cents=45, qty=10),
    ]

    task = asyncio.create_task(executor.execute(legs))

    await asyncio.sleep(0)
    broker.on_book_update("LEG-A", yes_ask=44, yes_size_at_price=5)
    broker.on_book_update("LEG-B", yes_ask=44, yes_size_at_price=1_000)
    # Unwind LEG-A: complementary NO ask must be within 55 + 5 = 60
    broker.on_book_update("LEG-A", no_ask=66, no_size_at_price=100)

    result = await task

    assert result.status == "held"
    assert result.unwind_result is not None
    assert result.unwind_result.action == "held"
    assert result.unwind_result.legs_held == ["LEG-A"]
    assert broker.position("LEG-A").qty == 10
    assert alerts
    assert any("slippage" in alert.lower() for alert in alerts)
