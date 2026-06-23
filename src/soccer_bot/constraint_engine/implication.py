from __future__ import annotations

from dataclasses import dataclass

from soccer_bot.fees import taker_fee_cents
from soccer_bot.market_graph.models import ImplicationEdge
from soccer_bot.types import OrderBook


@dataclass(frozen=True, slots=True)
class ImplicationViolation:
    narrow_ticker: str
    broad_ticker: str
    narrow_yes_ask: int
    broad_yes_ask: int
    edge_cents: int


def implication_edge_cents(
    narrow_yes_ask: int,
    broad_yes_ask: int,
    *,
    mode: str = "taker",
    buffer_cents: int = 1,
) -> int:
    gross = narrow_yes_ask - broad_yes_ask
    if mode == "maker":
        return gross - buffer_cents
    return gross - taker_fee_cents(narrow_yes_ask) - taker_fee_cents(broad_yes_ask) - buffer_cents


def detect_implication_violation(
    edge: ImplicationEdge,
    books: dict[str, OrderBook],
    *,
    mode: str = "taker",
    buffer_cents: int = 1,
) -> ImplicationViolation | None:
    if edge.conditional:
        return None

    narrow_book = books.get(edge.narrow_ticker)
    broad_book = books.get(edge.broad_ticker)
    if narrow_book is None or broad_book is None:
        return None

    narrow_yes_ask = narrow_book.yes_ask
    broad_yes_ask = broad_book.yes_ask
    if narrow_yes_ask is None or broad_yes_ask is None:
        return None

    edge_cents = implication_edge_cents(
        narrow_yes_ask,
        broad_yes_ask,
        mode=mode,
        buffer_cents=buffer_cents,
    )
    if edge_cents <= 0:
        return None

    return ImplicationViolation(
        narrow_ticker=edge.narrow_ticker,
        broad_ticker=edge.broad_ticker,
        narrow_yes_ask=narrow_yes_ask,
        broad_yes_ask=broad_yes_ask,
        edge_cents=edge_cents,
    )


def scan_implication_violations(
    edges: list[ImplicationEdge],
    books: dict[str, OrderBook],
    *,
    mode: str = "taker",
    buffer_cents: int = 1,
) -> list[ImplicationViolation]:
    violations: list[ImplicationViolation] = []
    for edge in edges:
        violation = detect_implication_violation(
            edge,
            books,
            mode=mode,
            buffer_cents=buffer_cents,
        )
        if violation is not None:
            violations.append(violation)
    return violations
