from __future__ import annotations

from dataclasses import replace
from typing import Any

from soccer_bot.types import OrderBook, PriceLevel


class SeqGapError(ValueError):
    """Raised when a delta message skips sequence numbers."""


class OrderBookStore:
    def __init__(self) -> None:
        self._books: dict[str, OrderBook] = {}

    def apply_snapshot(self, msg: dict[str, Any]) -> None:
        ticker = str(msg["ticker"])
        self._books[ticker] = OrderBook(
            ticker=ticker,
            yes_bids=self._parse_levels(msg.get("yes", [])),
            no_bids=self._parse_levels(msg.get("no", [])),
            seq=int(msg["seq"]),
        )

    def apply_delta(self, msg: dict[str, Any]) -> None:
        ticker = str(msg["ticker"])
        book = self._books[ticker]
        next_seq = int(msg["seq"])
        if next_seq != book.seq + 1:
            raise SeqGapError(f"Expected seq {book.seq + 1}, got {next_seq}")

        updated_yes = self._apply_side_updates(book.yes_bids, msg.get("yes", []))
        updated_no = self._apply_side_updates(book.no_bids, msg.get("no", []))
        self._books[ticker] = replace(book, yes_bids=updated_yes, no_bids=updated_no, seq=next_seq)

    def get(self, ticker: str) -> OrderBook:
        return self._books[ticker]

    @staticmethod
    def _parse_levels(levels: list[Any]) -> list[PriceLevel]:
        parsed = [PriceLevel(price_cents=price, size=size) for price, size in _iter_levels(levels) if size > 0]
        return sorted(parsed, key=lambda level: level.price_cents, reverse=True)

    @staticmethod
    def _apply_side_updates(existing: list[PriceLevel], updates: list[Any]) -> list[PriceLevel]:
        by_price = {level.price_cents: level.size for level in existing}
        for price, size in _iter_levels(updates):
            if size <= 0:
                by_price.pop(price, None)
            else:
                by_price[price] = size
        return sorted(
            [PriceLevel(price_cents=price, size=size) for price, size in by_price.items()],
            key=lambda level: level.price_cents,
            reverse=True,
        )


def _iter_levels(levels: list[Any]) -> list[tuple[int, int]]:
    parsed: list[tuple[int, int]] = []
    for level in levels:
        if isinstance(level, dict):
            parsed.append((int(level["price"]), int(level["size"])))
        else:
            parsed.append((int(level[0]), int(level[1])))
    return parsed
