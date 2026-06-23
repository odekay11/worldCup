from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Callable

from soccer_bot.execution.engine import ExecutionEngine
from soccer_bot.execution.paper_broker import PaperBroker, PaperOrder
from soccer_bot.execution.unwind import UnwindLeg, UnwindResult, unwind_partial_basket


@dataclass(frozen=True)
class BasketLeg:
    ticker: str
    side: str
    price_cents: int
    qty: int


@dataclass(frozen=True)
class PlacedLeg:
    leg: BasketLeg
    order: PaperOrder


@dataclass(frozen=True)
class BasketResult:
    basket_id: str
    status: str
    legs: list[PlacedLeg]
    unwind_result: UnwindResult | None = None


class BasketExecutor:
    def __init__(
        self,
        engine: ExecutionEngine,
        broker: PaperBroker,
        *,
        partial_timeout_sec: float = 30,
        slippage_cap_cents: int = 5,
        on_alert: Callable[[str], None] | None = None,
        poll_interval_sec: float = 0.01,
    ) -> None:
        self._engine = engine
        self._broker = broker
        self._partial_timeout_sec = partial_timeout_sec
        self._slippage_cap_cents = slippage_cap_cents
        self._on_alert = on_alert
        self._poll_interval_sec = poll_interval_sec

    async def execute(self, legs: list[BasketLeg]) -> BasketResult:
        basket_id = str(uuid.uuid4())
        placed = await self._place_legs(basket_id, legs)

        if self._all_filled(placed):
            return BasketResult(basket_id=basket_id, status="complete", legs=placed)

        deadline = asyncio.get_running_loop().time() + self._partial_timeout_sec
        while asyncio.get_running_loop().time() < deadline:
            if self._all_filled(placed):
                return BasketResult(basket_id=basket_id, status="complete", legs=placed)
            await asyncio.sleep(self._poll_interval_sec)

        filled = [placed_leg for placed_leg in placed if placed_leg.order.status == "filled"]
        unfilled = [placed_leg for placed_leg in placed if placed_leg.order.status != "filled"]

        if not filled:
            return BasketResult(basket_id=basket_id, status="incomplete", legs=placed)

        for placed_leg in unfilled:
            self._broker.cancel_order(placed_leg.order)

        unwind_legs = [
            UnwindLeg(
                ticker=placed_leg.leg.ticker,
                side=placed_leg.leg.side,
                price_cents=placed_leg.leg.price_cents,
                qty=placed_leg.leg.qty,
                order=placed_leg.order,
            )
            for placed_leg in filled
        ]
        unwind_result = await unwind_partial_basket(
            unwind_legs,
            self._broker,
            slippage_cap_cents=self._slippage_cap_cents,
            on_alert=self._on_alert,
        )

        status = "unwound" if unwind_result.action == "unwound" else "held"
        return BasketResult(
            basket_id=basket_id,
            status=status,
            legs=placed,
            unwind_result=unwind_result,
        )

    async def _place_legs(self, basket_id: str, legs: list[BasketLeg]) -> list[PlacedLeg]:
        placed: list[PlacedLeg] = []
        for leg in legs:
            order = await self._engine.place_limit(
                ticker=leg.ticker,
                side=leg.side,
                price_cents=leg.price_cents,
                qty=leg.qty,
                basket_id=basket_id,
            )
            placed.append(PlacedLeg(leg=leg, order=order))
        return placed

    @staticmethod
    def _all_filled(placed: list[PlacedLeg]) -> bool:
        return all(placed_leg.order.status == "filled" for placed_leg in placed)
