from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from soccer_bot.execution.paper_broker import PaperBroker, PaperOrder


@dataclass(frozen=True)
class UnwindLeg:
    ticker: str
    side: str
    price_cents: int
    qty: int
    order: PaperOrder


@dataclass(frozen=True)
class UnwindResult:
    action: str
    legs_unwound: list[str]
    legs_held: list[str]
    alerts: list[str]


def _flatten_side(entry_side: str) -> str:
    return "no" if entry_side == "yes" else "yes"


def _max_taker_price_cents(entry_side: str, entry_price_cents: int, slippage_cap_cents: int) -> int:
    complementary = 100 - entry_price_cents
    return complementary + slippage_cap_cents


async def unwind_partial_basket(
    filled_legs: list[UnwindLeg],
    broker: PaperBroker,
    *,
    slippage_cap_cents: int,
    hold_if_slippage_exceeded: bool = True,
    on_alert: Callable[[str], None] | None = None,
) -> UnwindResult:
    legs_unwound: list[str] = []
    legs_held: list[str] = []
    alerts: list[str] = []

    for leg in filled_legs:
        flatten_side = _flatten_side(leg.side)
        if hold_if_slippage_exceeded:
            max_price = _max_taker_price_cents(leg.side, leg.price_cents, slippage_cap_cents)
        else:
            max_price = 99
        unwind_order = await broker.place_taker(
            leg.ticker,
            side=flatten_side,
            qty=leg.qty,
            max_price_cents=max_price,
        )
        if unwind_order.status == "filled":
            legs_unwound.append(leg.ticker)
            continue

        legs_held.append(leg.ticker)
        message = (
            f"Held {leg.ticker}: taker unwind slippage exceeded "
            f"(cap {slippage_cap_cents}c, max acceptable {max_price}c)"
        )
        alerts.append(message)
        if on_alert is not None:
            on_alert(message)

    action = "unwound" if legs_unwound and not legs_held else "held"
    if legs_unwound and legs_held:
        action = "held"

    return UnwindResult(
        action=action,
        legs_unwound=legs_unwound,
        legs_held=legs_held,
        alerts=alerts,
    )
