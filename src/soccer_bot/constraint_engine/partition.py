from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from soccer_bot.fees import taker_fee_cents
from soccer_bot.market_graph.models import PartitionSet
from soccer_bot.types import OrderBook


@dataclass(frozen=True, slots=True)
class PartitionBasket:
    partition_id: str
    contract_type: str
    kind: str
    tickers: list[str]
    prices_cents: list[int]
    edge_cents: int
    max_qty: int


def partition_underround_edge_cents(
    asks: Sequence[int],
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> int:
    gross = 100 - sum(asks)
    if mode == "maker":
        return gross - buffer_cents
    fees = sum(taker_fee_cents(ask) for ask in asks)
    return gross - fees - buffer_cents


def partition_overround_edge_cents(
    bids: Sequence[int],
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> int:
    gross = sum(bids) - 100
    if mode == "maker":
        return gross - buffer_cents
    fees = sum(taker_fee_cents(bid) for bid in bids)
    return gross - fees - buffer_cents


def _best_yes_ask(book: OrderBook) -> int | None:
    return book.yes_ask


def _best_yes_bid(book: OrderBook) -> int | None:
    return book.yes_bids[0].price_cents if book.yes_bids else None


def _ask_depth(book: OrderBook) -> int | None:
    return book.no_bids[0].size if book.no_bids else None


def _bid_depth(book: OrderBook) -> int | None:
    return book.yes_bids[0].size if book.yes_bids else None


def _partition_books(
    partition: PartitionSet,
    books: Mapping[str, OrderBook],
) -> list[OrderBook] | None:
    partition_books: list[OrderBook] = []
    for ticker in partition.tickers:
        book = books.get(ticker)
        if book is None:
            return None
        partition_books.append(book)
    return partition_books


def detect_underround_basket(
    partition: PartitionSet,
    books: Mapping[str, OrderBook],
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> PartitionBasket | None:
    partition_books = _partition_books(partition, books)
    if partition_books is None:
        return None

    asks: list[int] = []
    depths: list[int] = []
    for book in partition_books:
        yes_ask = _best_yes_ask(book)
        depth = _ask_depth(book)
        if yes_ask is None or depth is None:
            return None
        asks.append(yes_ask)
        depths.append(depth)

    edge = partition_underround_edge_cents(asks, mode=mode, buffer_cents=buffer_cents)
    if edge <= 0:
        return None

    return PartitionBasket(
        partition_id=partition.id,
        contract_type=partition.contract_type,
        kind="underround",
        tickers=list(partition.tickers),
        prices_cents=asks,
        edge_cents=edge,
        max_qty=min(depths),
    )


def detect_overround_basket(
    partition: PartitionSet,
    books: Mapping[str, OrderBook],
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> PartitionBasket | None:
    partition_books = _partition_books(partition, books)
    if partition_books is None:
        return None

    bids: list[int] = []
    depths: list[int] = []
    for book in partition_books:
        yes_bid = _best_yes_bid(book)
        depth = _bid_depth(book)
        if yes_bid is None or depth is None:
            return None
        bids.append(yes_bid)
        depths.append(depth)

    edge = partition_overround_edge_cents(bids, mode=mode, buffer_cents=buffer_cents)
    if edge <= 0:
        return None

    return PartitionBasket(
        partition_id=partition.id,
        contract_type=partition.contract_type,
        kind="overround",
        tickers=list(partition.tickers),
        prices_cents=bids,
        edge_cents=edge,
        max_qty=min(depths),
    )


def detect_partition_arbs(
    partition: PartitionSet,
    books: Mapping[str, OrderBook],
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> list[PartitionBasket]:
    baskets: list[PartitionBasket] = []
    underround = detect_underround_basket(
        partition, books, mode=mode, buffer_cents=buffer_cents
    )
    if underround is not None:
        baskets.append(underround)
    overround = detect_overround_basket(
        partition, books, mode=mode, buffer_cents=buffer_cents
    )
    if overround is not None:
        baskets.append(overround)
    return baskets


def scan_partition_sets(
    partitions: Sequence[PartitionSet],
    books: Mapping[str, OrderBook],
    *,
    mode: str = "maker",
    buffer_cents: int = 1,
) -> list[PartitionBasket]:
    baskets: list[PartitionBasket] = []
    for partition in partitions:
        baskets.extend(
            detect_partition_arbs(
                partition, books, mode=mode, buffer_cents=buffer_cents
            )
        )
    return baskets
