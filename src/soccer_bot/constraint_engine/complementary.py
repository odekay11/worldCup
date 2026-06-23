from __future__ import annotations

from dataclasses import dataclass

from soccer_bot.fees import complementary_arb_edge_cents
from soccer_bot.types import OrderBook


@dataclass(frozen=True, slots=True)
class ComplementaryOpportunity:
    ticker: str
    yes_ask: int
    no_ask: int
    edge_cents: int
    max_qty: int


def complementary_edge_cents(
    book: OrderBook,
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> int | None:
    yes_ask = book.yes_ask
    no_ask = book.no_ask
    if yes_ask is None or no_ask is None:
        return None
    return complementary_arb_edge_cents(
        yes_ask, no_ask, mode=mode, buffer_cents=buffer_cents
    )


def detect_complementary_arb(
    book: OrderBook,
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> ComplementaryOpportunity | None:
    edge = complementary_edge_cents(book, mode=mode, buffer_cents=buffer_cents)
    if edge is None or edge <= 0:
        return None
    yes_ask = book.yes_ask
    no_ask = book.no_ask
    assert yes_ask is not None and no_ask is not None
    max_qty = min(book.yes_bids[0].size, book.no_bids[0].size)
    return ComplementaryOpportunity(
        ticker=book.ticker,
        yes_ask=yes_ask,
        no_ask=no_ask,
        edge_cents=edge,
        max_qty=max_qty,
    )
