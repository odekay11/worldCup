from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from soccer_bot.execution.paper_broker import PaperBroker, PaperOrder
from soccer_bot.execution.unwind import UnwindLeg, UnwindResult, unwind_partial_basket


@dataclass(frozen=True)
class KillSwitchConfig:
    flatten_on_trigger: bool = True
    max_unwind_slippage_cents: int = 5
    hold_if_slippage_exceeded: bool = True


@dataclass(frozen=True)
class OpenPosition:
    ticker: str
    side: str
    qty: int
    entry_price_cents: int


class KillSwitch:
    """Hard halt for new orders with optional position flattening (FR-30)."""

    def __init__(self, config: KillSwitchConfig) -> None:
        self._config = config
        self._triggered = False
        self._trigger_reason = ""

    @property
    def is_triggered(self) -> bool:
        return self._triggered

    @property
    def trigger_reason(self) -> str:
        return self._trigger_reason

    def trigger(self, reason: str = "manual") -> None:
        self._triggered = True
        self._trigger_reason = reason

    def reset(self) -> None:
        self._triggered = False
        self._trigger_reason = ""

    async def flatten(
        self,
        positions: list[OpenPosition],
        broker: PaperBroker,
        *,
        on_alert: Callable[[str], None] | None = None,
    ) -> UnwindResult:
        if not self._config.flatten_on_trigger:
            return UnwindResult(action="skipped", legs_unwound=[], legs_held=[], alerts=[])

        unwind_legs: list[UnwindLeg] = []
        for position in positions:
            if position.qty <= 0:
                continue
            unwind_legs.append(
                UnwindLeg(
                    ticker=position.ticker,
                    side=position.side,
                    price_cents=position.entry_price_cents,
                    qty=position.qty,
                    order=PaperOrder(
                        ticker=position.ticker,
                        side=position.side,
                        price_cents=position.entry_price_cents,
                        qty=position.qty,
                    ),
                )
            )

        if not unwind_legs:
            return UnwindResult(action="skipped", legs_unwound=[], legs_held=[], alerts=[])

        return await unwind_partial_basket(
            unwind_legs,
            broker,
            slippage_cap_cents=self._config.max_unwind_slippage_cents,
            hold_if_slippage_exceeded=self._config.hold_if_slippage_exceeded,
            on_alert=on_alert,
        )
